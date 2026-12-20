//! Bounded LRU Content-Addressed Asset Store (CAS) keyed by lowercase SHA-256 hex digest.
//!
//! Blobs live at `<root>/<hash[0..2]>/<hash>` and are hydrated into per-job working dirs
//! via hardlink (0-copy, ~0.05ms) with cross-device copy fallback.

use sha2::{Digest, Sha256};
use std::fs::{self, File};
use std::io::{self, Read};
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::time::{SystemTime, UNIX_EPOCH};

pub struct CasStore {
    root: PathBuf,
    max_bytes: u64,
    gc_lock: Mutex<()>,
}

pub fn is_valid_sha256(s: &str) -> bool {
    s.len() == 64 && s.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

fn now_system() -> SystemTime {
    SystemTime::now()
}

fn touch_mtime(path: &Path) {
    if let Ok(f) = File::options().write(true).open(path) {
        let _ = f.set_modified(now_system());
    }
}

fn file_sha256(path: &Path) -> Result<String, String> {
    let mut f = File::open(path).map_err(|e| format!("打开 CAS 源文件失败: {e}"))?;
    let mut hasher = Sha256::new();
    let mut buf = [0u8; 64 * 1024];
    loop {
        let n = f.read(&mut buf).map_err(|e| format!("读取 CAS 源文件失败: {e}"))?;
        if n == 0 {
            break;
        }
        hasher.update(&buf[..n]);
    }
    let digest = hasher.finalize();
    let mut hex = String::with_capacity(64);
    for byte in digest {
        use std::fmt::Write;
        let _ = write!(&mut hex, "{byte:02x}");
    }
    Ok(hex)
}

impl CasStore {
    pub fn new(root: PathBuf, max_bytes: u64) -> Self {
        let _ = fs::create_dir_all(&root);
        Self {
            root,
            max_bytes,
            gc_lock: Mutex::new(()),
        }
    }

    pub fn max_mib(&self) -> u64 {
        self.max_bytes / (1024 * 1024)
    }

    pub fn blob_path(&self, hash: &str) -> Result<PathBuf, String> {
        if !is_valid_sha256(hash) {
            return Err(format!("非法 SHA-256 哈希: {hash}"));
        }
        Ok(self.root.join(&hash[..2]).join(hash))
    }

    pub fn has(&self, hash: &str) -> bool {
        let Ok(bp) = self.blob_path(hash) else {
            return false;
        };
        if bp.is_file() {
            touch_mtime(&bp);
            return true;
        }
        false
    }

    pub fn put_verified(&self, expected_hash: &str, src_path: &Path) -> Result<u64, String> {
        let dest = self.blob_path(expected_hash)?;
        if let Ok(meta) = fs::metadata(&dest) {
            if meta.is_file() {
                touch_mtime(&dest);
                return Ok(meta.len());
            }
        }
        let actual = file_sha256(src_path)?;
        if actual != expected_hash {
            return Err(format!("CAS SHA-256 不匹配: expected={expected_hash}, actual={actual}"));
        }
        let parent = dest.parent().ok_or_else(|| "CAS 分片目录缺失".to_string())?;
        fs::create_dir_all(parent).map_err(|e| format!("创建 CAS 分片目录失败: {e}"))?;
        let tmp_name = format!(".tmp.{expected_hash}.{}", uuid::Uuid::new_v4().simple());
        let tmp_path = parent.join(tmp_name);

        let size = match fs::hard_link(src_path, &tmp_path) {
            Ok(()) => fs::metadata(&tmp_path).map(|m| m.len()).unwrap_or(0),
            Err(_) => fs::copy(src_path, &tmp_path).map_err(|e| format!("写入 CAS 临时文件失败: {e}"))?,
        };
        if let Err(e) = fs::rename(&tmp_path, &dest) {
            let _ = fs::remove_file(&tmp_path);
            if dest.is_file() {
                return Ok(size);
            }
            return Err(format!("原子提交 CAS 对象失败: {e}"));
        }
        touch_mtime(&dest);
        self.gc_if_needed();
        Ok(size)
    }

    pub fn hydrate_link(&self, hash: &str, dest_path: &Path) -> Result<(), String> {
        let blob = self.blob_path(hash)?;
        if !blob.is_file() {
            return Err(format!("CAS 对象不存在: {hash}"));
        }
        if let Some(parent) = dest_path.parent() {
            fs::create_dir_all(parent).map_err(|e| format!("创建目标资产目录失败: {e}"))?;
        }
        if dest_path.exists() {
            let _ = fs::remove_file(dest_path);
        }
        match fs::hard_link(&blob, dest_path) {
            Ok(()) => {}
            Err(e) if e.kind() == io::ErrorKind::CrossesDevices || e.raw_os_error() == Some(18) => {
                fs::copy(&blob, dest_path).map_err(|ce| format!("跨设备复制 CAS 失败: {ce}"))?;
            }
            Err(_) => {
                // Fallback to copy if filesystem forbids hardlinks (e.g. certain network/virtual mounts)
                fs::copy(&blob, dest_path).map_err(|ce| format!("复制 CAS 失败: {ce}"))?;
            }
        }
        touch_mtime(&blob);
        Ok(())
    }

    fn collect_entries(&self) -> Vec<(PathBuf, u64, SystemTime)> {
        let mut items = Vec::new();
        let Ok(shards) = fs::read_dir(&self.root) else {
            return items;
        };
        for shard in shards.flatten() {
            let s_path = shard.path();
            if !s_path.is_dir() {
                continue;
            }
            let Ok(files) = fs::read_dir(&s_path) else {
                continue;
            };
            for ent in files.flatten() {
                let p = ent.path();
                let Some(name) = p.file_name().and_then(|n| n.to_str()) else {
                    continue;
                };
                if name.starts_with(".tmp.") || !is_valid_sha256(name) {
                    continue;
                }
                if let Ok(meta) = ent.metadata() {
                    if meta.is_file() {
                        let mt = meta.modified().unwrap_or(UNIX_EPOCH);
                        items.push((p, meta.len(), mt));
                    }
                }
            }
        }
        items
    }

    pub fn stats(&self) -> (usize, u64) {
        let entries = self.collect_entries();
        let total_bytes = entries.iter().map(|(_, sz, _)| *sz).sum();
        (entries.len(), total_bytes)
    }

    pub fn gc_if_needed(&self) {
        if self.max_bytes == 0 {
            return;
        }
        let Ok(_guard) = self.gc_lock.try_lock() else {
            return;
        };
        let mut entries = self.collect_entries();
        let mut total_bytes: u64 = entries.iter().map(|(_, sz, _)| *sz).sum();
        if total_bytes <= self.max_bytes {
            return;
        }
        let target_bytes = (self.max_bytes as f64 * 0.85) as u64;
        entries.sort_by_key(|(_, _, mt)| *mt);
        for (path, sz, _) in entries {
            if total_bytes <= target_bytes {
                break;
            }
            if fs::remove_file(&path).is_ok() {
                total_bytes = total_bytes.saturating_sub(sz);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::thread;
    use std::time::Duration;

    fn temp_dir(prefix: &str) -> PathBuf {
        let d = std::env::temp_dir().join(format!("{prefix}_{}", uuid::Uuid::new_v4().simple()));
        fs::create_dir_all(&d).unwrap();
        d
    }

    fn sha256_bytes(data: &[u8]) -> String {
        let d = Sha256::digest(data);
        let mut out = String::with_capacity(64);
        for b in d {
            use std::fmt::Write;
            let _ = write!(&mut out, "{b:02x}");
        }
        out
    }

    #[test]
    fn validates_sha256_strictly() {
        let good = sha256_bytes(b"hello");
        assert!(is_valid_sha256(&good));
        assert!(!is_valid_sha256(&good.to_uppercase()));
        assert!(!is_valid_sha256("../etc/passwd"));
        assert!(!is_valid_sha256("abcd"));
    }

    #[test]
    fn put_verify_and_hydrate_hardlink() {
        let root = temp_dir("opl_cas_test");
        let cas = CasStore::new(root.join("cas"), 1024 * 1024);
        let src = root.join("src.bin");
        let payload = b"papercut-theatre-asset-payload";
        fs::write(&src, payload).unwrap();
        let h = sha256_bytes(payload);

        let wrong = sha256_bytes(b"different");
        assert!(cas.put_verified(&wrong, &src).is_err());
        assert!(!cas.has(&wrong));

        let sz = cas.put_verified(&h, &src).unwrap();
        assert_eq!(sz, payload.len() as u64);
        assert!(cas.has(&h));

        let dst = root.join("job/assets/item.bin");
        cas.hydrate_link(&h, &dst).unwrap();
        assert_eq!(fs::read(&dst).unwrap(), payload);
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn evicts_oldest_mtime_under_cap() {
        let root = temp_dir("opl_cas_gc");
        let cas = CasStore::new(root.join("cas"), 200);
        let a = vec![b'a'; 100];
        let b = vec![b'b'; 100];
        let c = vec![b'c'; 100];
        let ha = sha256_bytes(&a);
        let hb = sha256_bytes(&b);
        let hc = sha256_bytes(&c);

        let fa = root.join("a");
        let fb = root.join("b");
        let fc = root.join("c");
        fs::write(&fa, &a).unwrap();
        fs::write(&fb, &b).unwrap();
        fs::write(&fc, &c).unwrap();

        cas.put_verified(&ha, &fa).unwrap();
        thread::sleep(Duration::from_millis(20));
        cas.put_verified(&hb, &fb).unwrap();
        thread::sleep(Duration::from_millis(20));
        cas.put_verified(&hc, &fc).unwrap();

        assert!(!cas.has(&ha), "oldest blob should have been evicted");
        assert!(cas.has(&hc), "newest blob must remain");
        let _ = fs::remove_dir_all(&root);
    }
}
