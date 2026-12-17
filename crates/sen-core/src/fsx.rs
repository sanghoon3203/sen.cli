//! Cross-platform filesystem helpers with strict non-destructive output guarantees.

use crate::error::{Fail, R};
use sha2::{Digest, Sha256};
use std::io::Write;
use std::path::{Component, Path, PathBuf};

pub fn sha256_hex(bytes: &[u8]) -> String {
    let d = Sha256::digest(bytes);
    let mut s = String::with_capacity(64);
    for b in d {
        s.push_str(&format!("{:02x}", b));
    }
    s
}

pub fn io_fail(e: std::io::Error) -> Fail {
    use std::io::ErrorKind::*;
    let code = match e.kind() {
        NotFound => "ENOENT",
        PermissionDenied => "EPERM",
        AlreadyExists => "EEXIST",
        IsADirectory => "EISDIR",
        NotADirectory => "ENOTDIR",
        InvalidInput => "EINVAL",
        _ => return Fail::with("E_CLI_OPERATION", e.to_string()),
    };
    Fail::new(code)
}

pub fn read(path: &Path) -> R<Vec<u8>> {
    std::fs::read(path).map_err(io_fail)
}

pub fn read_text(path: &Path) -> R<String> {
    std::fs::read_to_string(path).map_err(io_fail)
}

/// Write a brand-new file using create_new(true) + fsync; never overwrites an existing file.
pub fn write_new(path: &Path, bytes: &[u8]) -> R<()> {
    if let Some(parent) = path.parent() {
        if !parent.as_os_str().is_empty() {
            std::fs::create_dir_all(parent).map_err(io_fail)?;
        }
    }
    let mut f = std::fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(path)
        .map_err(io_fail)?;
    f.write_all(bytes).map_err(io_fail)?;
    f.sync_all().map_err(io_fail)?;
    Ok(())
}

/// Lexical path normalization relative to current working directory.
pub fn resolve(file: &str) -> String {
    let p = Path::new(file);
    let joined = if p.is_absolute() {
        p.to_path_buf()
    } else {
        std::env::current_dir().unwrap_or_else(|_| PathBuf::from(".")).join(p)
    };
    let mut norm = PathBuf::new();
    for comp in joined.components() {
        match comp {
            Component::CurDir => {}
            Component::ParentDir => {
                norm.pop();
            }
            c => norm.push(c.as_os_str()),
        }
    }
    norm.to_string_lossy().into_owned()
}

fn is_unc(file: &str) -> bool {
    file.starts_with(r"\\") || file.starts_with("//")
}

/// Resolve a local .jww or .jwc CAD file path, rejecting UNC network paths.
pub fn cad_path(file: &str) -> R<String> {
    let bad = || Fail::with("E_CLI_FILE", "a local .jww or .jwc file");
    if file.trim().is_empty() || is_unc(file) {
        return Err(bad());
    }
    let resolved = resolve(file);
    let lower = resolved.to_ascii_lowercase();
    if !(lower.ends_with(".jww") || lower.ends_with(".jwc")) {
        return Err(bad());
    }
    Ok(resolved)
}

/// Resolve a local .jww file path, rejecting UNC network paths.
pub fn jww_path(file: &str) -> R<String> {
    let bad = || Fail::with("E_CLI_FILE", "a local .jww file");
    if file.trim().is_empty() || is_unc(file) {
        return Err(bad());
    }
    let resolved = resolve(file);
    if !resolved.to_ascii_lowercase().ends_with(".jww") {
        return Err(bad());
    }
    Ok(resolved)
}

pub fn realpath(path: &str) -> R<String> {
    let p = std::fs::canonicalize(path).map_err(io_fail)?;
    let s = p.to_string_lossy().into_owned();
    Ok(match s.strip_prefix(r"\\?\UNC\") {
        Some(r) => format!(r"\\{}", r),
        None => s.strip_prefix(r"\\?\").map(str::to_owned).unwrap_or(s),
    })
}

pub fn path_buf(s: &str) -> PathBuf {
    PathBuf::from(s)
}
