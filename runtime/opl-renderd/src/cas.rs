//! Bounded LRU Content-Addressed Asset Store (CAS) keyed by lowercase SHA-256 hex digest.

use sha2::{Digest, Sha256};
use std::fs::{self, File};
use std::io::Read;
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

fn touch_mtime(path: &Path) {
    if let Ok(f) = File::options().write(true).open(path) { let _ = f.set_modified(SystemTime::now()); }
}

fn file_sha256(path: &Path) -> Result<String, String> {
    let mut f = File::open(path).map_err(|e| format!("打开 CAS 源文件失败: {e}"))?;
    let mut hasher = Sha256::new();
    let mut buf = [0u8; 64 * 1024];
    loop {
        let n = f.read(&mut buf).map_err(|e| format!("读取 CAS 源文件失败: {e}"))?;
        if n == 0 { break; }
        hasher.update(&buf[..n]);
    }
    Ok(format!("{:x}", hasher.finalize()))
}

impl CasStore {
    pub fn new(root: PathBuf, max_bytes: u64) -> Self {
        let _ = fs::create_dir_all(&root);
        Self { root, max_bytes, gc_lock: Mutex::new(()) }
    }
    pub fn max_mib(&self) -> u64 { self.max_bytes / (1024 * 1024) }

    pub fn blob_path(&self, hash: &str) -> Result<PathBuf, String> {
        if !is_valid_sha256(hash) { return Err(format!("非法 SHA-256 哈希: {hash}")); }
        Ok(self.root.join(&hash[..2]).join(hash))
    }

    pub fn has(&self, hash: &str) -> bool {
        self.blob_path(hash).ok().filter(|p| p.is_file()).inspect(|p| touch_mtime(p)).is_some()
    }

    pub fn put_verified(&self, expected_hash: &str, src_path: &Path) -> Result<u64, String> {
        let dest = self.blob_path(expected_hash)?;
        if let Ok(meta) = fs::metadata(&dest).map(|m| m).and_then(|m| if m.is_file() { Ok(m) } else { Err(std::io::Error::from(std::io::ErrorKind::InvalidInput)) }) {
            touch_mtime(&dest);
            return Ok(meta.len());
        }
        let actual = file_sha256(src_path)?;
        if actual != expected_hash {
            return Err(format!("CAS SHA-256 不匹配: expected={expected_hash}, actual={actual}"));
        }
        let parent = dest.parent().ok_or("CAS 分片目录缺失")?;
        fs::create_dir_all(parent).map_err(|e| format!("创建 CAS 分片目录失败: {e}"))?;
        let tmp_path = parent.join(format!(".tmp.{expected_hash}.{}", uuid::Uuid::new_v4().simple()));
        let size = match fs::hard_link(src_path, &tmp_path) {
            Ok(()) => fs::metadata(&tmp_path).map(|m| m.len()).unwrap_or(0),
            Err(_) => fs::copy(src_path, &tmp_path).map_err(|e| format!("写入 CAS 临时文件失败: {e}"))?,
        };
        if let Err(e) = fs::rename(&tmp_path, &dest) {
            let _ = fs::remove_file(&tmp_path);
            if dest.is_file() { return Ok(size); }
            return Err(format!("原子提交 CAS 对象失败: {e}"));
        }
        touch_mtime(&dest);
        self.gc_if_needed();
        Ok(size)
    }

    pub fn hydrate_link(&self, hash: &str, dest_path: &Path) -> Result<(), String> {
        let blob = self.blob_path(hash)?;
        if !blob.is_file() { return Err(format!("CAS 对象不存在: {hash}")); }
        if let Some(parent) = dest_path.parent() {
            fs::create_dir_all(parent).map_err(|e| format!("创建目标资产目录失败: {e}"))?;
        }
        if dest_path.exists() { let _ = fs::remove_file(dest_path); }
        if fs::hard_link(&blob, dest_path).is_err() {
            fs::copy(&blob, dest_path).map_err(|ce| format!("复制 CAS 失败: {ce}"))?;
        }
        touch_mtime(&blob);
        Ok(())
    }

    fn collect_entries(&self) -> Vec<(PathBuf, u64, SystemTime)> {
        let mut items = Vec::new();
        for shard in fs::read_dir(&self.root).into_iter().flatten().flatten() {
            if !shard.path().is_dir() { continue; }
            for ent in fs::read_dir(shard.path()).into_iter().flatten().flatten() {
                let p = ent.path();
                let valid = p.file_name().and_then(|n| n.to_str()).map(|n| !n.starts_with(".tmp.") && is_valid_sha256(n)).unwrap_or(false);
                if valid {
                    if let Some(meta) = ent.metadata().ok().filter(|m| m.is_file()) {
                        items.push((p, meta.len(), meta.modified().unwrap_or(UNIX_EPOCH)));
                    }
                }
            }
        }
        items
    }

    pub fn stats(&self) -> (usize, u64) {
        let entries = self.collect_entries();
        (entries.len(), entries.iter().map(|(_, sz, _)| *sz).sum())
    }

    pub fn gc_if_needed(&self) {
        if self.max_bytes == 0 { return; }
        let Ok(_g) = self.gc_lock.try_lock() else { return; };
        let mut entries = self.collect_entries();
        let mut total: u64 = entries.iter().map(|(_, sz, _)| *sz).sum();
        if total <= self.max_bytes { return; }
        let target = (self.max_bytes as f64 * 0.85) as u64;
        entries.sort_by_key(|(_, _, mt)| *mt);
        for (path, sz, _) in entries {
            if total <= target { break; }
            if fs::remove_file(&path).is_ok() { total = total.saturating_sub(sz); }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::Duration;

    fn tmp(pfx: &str) -> PathBuf {
        let d = std::env::temp_dir().join(format!("{pfx}_{}", uuid::Uuid::new_v4().simple()));
        fs::create_dir_all(&d).unwrap();
        d
    }
    fn sha_hex(b: &[u8]) -> String { format!("{:x}", Sha256::digest(b)) }

    #[test]
    fn validates_sha256_put_hydrate_and_lru_eviction() {
        let root = tmp("opl_cas_all");
        let cas = CasStore::new(root.join("cas"), 200);
        let good = sha_hex(b"hello");
        assert!(is_valid_sha256(&good) && !is_valid_sha256(&good.to_uppercase()) && !is_valid_sha256("../etc/passwd"));
        let (fa, fb, fc) = (root.join("a"), root.join("b"), root.join("c"));
        let (a, b, c) = (vec![b'a'; 100], vec![b'b'; 100], vec![b'c'; 100]);
        for (p, d) in [(&fa, &a), (&fb, &b), (&fc, &c)] { fs::write(p, d).unwrap(); }
        assert!(cas.put_verified(&sha_hex(b"wrong"), &fa).is_err());
        let (ha, hb, hc) = (sha_hex(&a), sha_hex(&b), sha_hex(&c));
        assert_eq!(cas.put_verified(&ha, &fa).unwrap(), 100);
        let dst = root.join("job/item.bin");
        cas.hydrate_link(&ha, &dst).unwrap();
        assert_eq!(fs::read(&dst).unwrap(), a);
        std::thread::sleep(Duration::from_millis(20));
        cas.put_verified(&hb, &fb).unwrap();
        std::thread::sleep(Duration::from_millis(20));
        cas.put_verified(&hc, &fc).unwrap();
        assert!(!cas.has(&ha) && cas.has(&hc));
        let _ = fs::remove_dir_all(&root);
    }
}
