// Self-contained POSIX Shared Memory N-API v8 bridge for AutoCast `opl-renderd` 0.9.0 (`shm_nv12_v2`).
// Zero external header dependency (`node_api.h` ABI declarations inlined for stable N-API v1..v8),
// V8 Memory-Cage safe (copies directly from Node Buffer/Uint8Array into process-wide mmap ring slots
// under reader-writer lock so `worker_threads` write concurrently without use-after-munmap hazards).

#define _DARWIN_C_SOURCE
#define _POSIX_C_SOURCE 200809L

#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

typedef struct napi_env__* napi_env;
typedef struct napi_value__* napi_value;
typedef struct napi_callback_info__* napi_callback_info;
typedef napi_value (*napi_callback)(napi_env env, napi_callback_info info);

typedef enum {
  napi_ok = 0,
} napi_status;

typedef enum {
  napi_int8_array = 0,
  napi_uint8_array = 1,
  napi_uint8_clamped_array = 2,
} napi_typedarray_type;

#if defined(__GNUC__)
#define NAPI_EXPORT __attribute__((visibility("default")))
#else
#define NAPI_EXPORT
#endif

extern napi_status napi_get_undefined(napi_env env, napi_value* result);
extern napi_status napi_get_boolean(napi_env env, bool value, napi_value* result);
extern napi_status napi_create_uint32(napi_env env, uint32_t value, napi_value* result);
extern napi_status napi_create_function(
    napi_env env,
    const char* utf8name,
    size_t length,
    napi_callback cb,
    void* data,
    napi_value* result);
extern napi_status napi_set_named_property(
    napi_env env,
    napi_value object,
    const char* utf8name,
    napi_value value);
extern napi_status napi_get_cb_info(
    napi_env env,
    napi_callback_info cbinfo,
    size_t* argc,
    napi_value* argv,
    napi_value* this_arg,
    void** data);
extern napi_status napi_get_value_uint32(napi_env env, napi_value value, uint32_t* result);
extern napi_status napi_get_value_int64(napi_env env, napi_value value, int64_t* result);
extern napi_status napi_get_value_string_utf8(
    napi_env env,
    napi_value value,
    char* buf,
    size_t bufsize,
    size_t* result);
extern napi_status napi_is_buffer(napi_env env, napi_value value, bool* result);
extern napi_status napi_get_buffer_info(
    napi_env env,
    napi_value value,
    void** data,
    size_t* length);
extern napi_status napi_get_typedarray_info(
    napi_env env,
    napi_value typedarray,
    napi_typedarray_type* type,
    size_t* length,
    void** data,
    napi_value* arraybuffer,
    size_t* byte_offset);
extern napi_status napi_throw_error(napi_env env, const char* code, const char* msg);

#define MAX_SHM_SLOTS 64

typedef struct {
  uint8_t* base;
  size_t size;
  uint32_t gen;
  bool active;
} ShmEntry;

static pthread_rwlock_t g_shm_lock = PTHREAD_RWLOCK_INITIALIZER;
static ShmEntry g_entries[MAX_SHM_SLOTS];
static uint32_t g_next_gen = 1;

static napi_value throw_errno(napi_env env, const char* prefix) {
  char buf[256];
  snprintf(buf, sizeof(buf), "%s: %s (errno=%d)", prefix, strerror(errno), errno);
  napi_throw_error(env, "ERR_OPL_POSIX_SHM", buf);
  return NULL;
}

// openShm(name: string, totalBytes: number) -> uint32 handleId
static napi_value js_open_shm(napi_env env, napi_callback_info info) {
  size_t argc = 2;
  napi_value argv[2];
  if (napi_get_cb_info(env, info, &argc, argv, NULL, NULL) != napi_ok || argc < 2) {
    napi_throw_error(env, "ERR_INVALID_ARGS", "openShm(name, totalBytes) requires 2 arguments");
    return NULL;
  }

  char name[128];
  size_t name_len = 0;
  if (napi_get_value_string_utf8(env, argv[0], name, sizeof(name), &name_len) != napi_ok || name_len == 0) {
    napi_throw_error(env, "ERR_INVALID_ARGS", "invalid shm name");
    return NULL;
  }

  int64_t total_i64 = 0;
  if (napi_get_value_int64(env, argv[1], &total_i64) != napi_ok || total_i64 <= 0) {
    napi_throw_error(env, "ERR_INVALID_ARGS", "totalBytes must be > 0");
    return NULL;
  }
  size_t total_bytes = (size_t)total_i64;

  int fd = shm_open(name, O_RDWR, 0600);
  if (fd < 0) {
    return throw_errno(env, "shm_open failed");
  }

  void* ptr = mmap(NULL, total_bytes, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
  int saved_errno = errno;
  close(fd);
  if (ptr == MAP_FAILED) {
    errno = saved_errno;
    return throw_errno(env, "mmap failed");
  }

  pthread_rwlock_wrlock(&g_shm_lock);
  int chosen = -1;
  for (int i = 0; i < MAX_SHM_SLOTS; i++) {
    if (!g_entries[i].active) {
      chosen = i;
      break;
    }
  }
  if (chosen < 0) {
    pthread_rwlock_unlock(&g_shm_lock);
    munmap(ptr, total_bytes);
    napi_throw_error(env, "ERR_SHM_TABLE_FULL", "exceeded 64 concurrent POSIX SHM mappings");
    return NULL;
  }

  uint32_t gen = g_next_gen++;
  if (gen == 0 || gen > 0x00FFFFFFu) {
    g_next_gen = 2;
    gen = 1;
  }
  g_entries[chosen].base = (uint8_t*)ptr;
  g_entries[chosen].size = total_bytes;
  g_entries[chosen].gen = gen;
  g_entries[chosen].active = true;
  uint32_t handle = (gen << 8) | ((uint32_t)chosen & 0xFFu);
  pthread_rwlock_unlock(&g_shm_lock);

  napi_value out = NULL;
  napi_create_uint32(env, handle, &out);
  return out;
}

// writeShmSlot(handleId: uint32, byteOffset: number, src: Buffer | Uint8Array) -> uint32 bytesWritten
static napi_value js_write_shm_slot(napi_env env, napi_callback_info info) {
  size_t argc = 3;
  napi_value argv[3];
  if (napi_get_cb_info(env, info, &argc, argv, NULL, NULL) != napi_ok || argc < 3) {
    napi_throw_error(env, "ERR_INVALID_ARGS", "writeShmSlot(handle, offset, buf) requires 3 arguments");
    return NULL;
  }

  uint32_t handle = 0;
  int64_t offset_i64 = 0;
  if (napi_get_value_uint32(env, argv[0], &handle) != napi_ok ||
      napi_get_value_int64(env, argv[1], &offset_i64) != napi_ok ||
      offset_i64 < 0) {
    napi_throw_error(env, "ERR_INVALID_ARGS", "invalid handle or offset");
    return NULL;
  }

  void* src_ptr = NULL;
  size_t src_len = 0;
  bool is_buf = false;
  if (napi_is_buffer(env, argv[2], &is_buf) == napi_ok && is_buf) {
    if (napi_get_buffer_info(env, argv[2], &src_ptr, &src_len) != napi_ok) {
      napi_throw_error(env, "ERR_INVALID_ARGS", "failed to read Buffer info");
      return NULL;
    }
  } else {
    napi_typedarray_type ta_type;
    napi_value ab = NULL;
    size_t byte_off = 0;
    if (napi_get_typedarray_info(env, argv[2], &ta_type, &src_len, &src_ptr, &ab, &byte_off) != napi_ok) {
      napi_throw_error(env, "ERR_INVALID_ARGS", "third argument must be Buffer or TypedArray");
      return NULL;
    }
  }

  uint32_t slot = handle & 0xFFu;
  uint32_t gen = handle >> 8;
  size_t offset = (size_t)offset_i64;

  pthread_rwlock_rdlock(&g_shm_lock);
  if (slot >= MAX_SHM_SLOTS || !g_entries[slot].active || g_entries[slot].gen != gen) {
    pthread_rwlock_unlock(&g_shm_lock);
    napi_throw_error(env, "ERR_SHM_CLOSED", "POSIX SHM handle is closed or invalid");
    return NULL;
  }
  if (offset > g_entries[slot].size || src_len > g_entries[slot].size - offset) {
    pthread_rwlock_unlock(&g_shm_lock);
    napi_throw_error(env, "ERR_SHM_BOUNDS", "writeShmSlot out of SHM ring bounds");
    return NULL;
  }
  if (src_len > 0 && src_ptr != NULL) {
    memcpy(g_entries[slot].base + offset, src_ptr, src_len);
  }
  pthread_rwlock_unlock(&g_shm_lock);

  napi_value out = NULL;
  napi_create_uint32(env, (uint32_t)src_len, &out);
  return out;
}

// closeShm(handleId: uint32) -> boolean
static napi_value js_close_shm(napi_env env, napi_callback_info info) {
  size_t argc = 1;
  napi_value argv[1];
  if (napi_get_cb_info(env, info, &argc, argv, NULL, NULL) != napi_ok || argc < 1) {
    napi_value out = NULL;
    napi_get_boolean(env, false, &out);
    return out;
  }

  uint32_t handle = 0;
  if (napi_get_value_uint32(env, argv[0], &handle) != napi_ok) {
    napi_value out = NULL;
    napi_get_boolean(env, false, &out);
    return out;
  }

  uint32_t slot = handle & 0xFFu;
  uint32_t gen = handle >> 8;
  uint8_t* ptr_to_unmap = NULL;
  size_t size_to_unmap = 0;

  pthread_rwlock_wrlock(&g_shm_lock);
  if (slot < MAX_SHM_SLOTS && g_entries[slot].active && g_entries[slot].gen == gen) {
    ptr_to_unmap = g_entries[slot].base;
    size_to_unmap = g_entries[slot].size;
    g_entries[slot].base = NULL;
    g_entries[slot].size = 0;
    g_entries[slot].active = false;
  }
  pthread_rwlock_unlock(&g_shm_lock);

  bool closed = false;
  if (ptr_to_unmap != NULL && size_to_unmap > 0) {
    munmap(ptr_to_unmap, size_to_unmap);
    closed = true;
  }

  napi_value out = NULL;
  napi_get_boolean(env, closed, &out);
  return out;
}

NAPI_EXPORT int32_t node_api_module_get_api_version_v1(void) {
  return 8;
}

NAPI_EXPORT napi_value napi_register_module_v1(napi_env env, napi_value exports) {
  napi_value fn_open = NULL;
  napi_value fn_write = NULL;
  napi_value fn_close = NULL;

  napi_create_function(env, "openShm", 7, js_open_shm, NULL, &fn_open);
  napi_create_function(env, "writeShmSlot", 12, js_write_shm_slot, NULL, &fn_write);
  napi_create_function(env, "closeShm", 8, js_close_shm, NULL, &fn_close);

  napi_set_named_property(env, exports, "openShm", fn_open);
  napi_set_named_property(env, exports, "writeShmSlot", fn_write);
  napi_set_named_property(env, exports, "closeShm", fn_close);
  return exports;
}
