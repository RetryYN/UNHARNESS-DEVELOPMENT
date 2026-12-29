// Read-only comparison for the supervisor's immutable Linux checkout.
// The legacy invocation still accepts the ordered NUL-delimited paths.
#![forbid(unsafe_code)]
use sha2::{Digest, Sha256};
use std::{
    fs::{self, File},
    io::{self, Read, Write},
    path::{Component, Path},
    thread,
};

fn invalid() -> io::Error {
    io::Error::new(io::ErrorKind::InvalidInput, "invalid fixed export")
}

fn regular_path(name: &str) -> bool {
    !name.is_empty()
        && Path::new(name)
            .components()
            .all(|p| matches!(p, Component::Normal(_)))
}

// Support just the supervisor's literals, *.ext, *.* and **/*.ext.
// Unknown syntax and symlinks cannot produce a usable result.
fn expand(dir: &Path, leaf: &str, recurse: bool, paths: &mut Vec<String>) -> io::Result<()> {
    for entry in fs::read_dir(dir)? {
        let entry = entry?;
        let path = entry.path();
        let kind = entry.file_type()?;
        if recurse && kind.is_dir() {
            expand(&path, leaf, true, paths)?;
            continue;
        }
        let name = entry.file_name();
        let name = name.to_str().ok_or_else(invalid)?;
        let matches = if leaf == "*.*" {
            name.contains('.')
        } else {
            name.ends_with(&leaf[1..])
        };
        if matches {
            if !kind.is_file() {
                return Err(invalid());
            }
            paths.push(path.to_str().ok_or_else(invalid)?.to_owned());
        }
    }
    Ok(())
}

fn selected(patterns: &[&str]) -> io::Result<Vec<String>> {
    let mut paths = Vec::new();
    for pattern in patterns {
        if !regular_path(pattern) || pattern.contains(['?', '[', '\\']) {
            return Err(invalid());
        }
        // Check literal directory components before following the fixed patterns.
        let mut prefix = std::path::PathBuf::new();
        for part in pattern.split('/').take_while(|part| !part.contains('*')) {
            prefix.push(part);
            if fs::symlink_metadata(&prefix)?.is_symlink() {
                return Err(invalid());
            }
        }
        if !pattern.contains('*') {
            paths.push((*pattern).to_owned());
            continue;
        }
        let (parent, leaf) = pattern.rsplit_once('/').ok_or_else(invalid)?;
        let dir = parent.strip_suffix("/**").unwrap_or(parent);
        if dir.contains('*')
            || !leaf.starts_with("*.")
            || (leaf != "*.*" && leaf[1..].contains('*'))
        {
            return Err(invalid());
        }
        let start = paths.len();
        expand(Path::new(dir), leaf, dir != parent, &mut paths)?;
        // pathlib sorts by components, not by the bytes of the joined path.
        paths[start..].sort_unstable_by(|a, b| Path::new(a).cmp(Path::new(b)));
    }
    Ok(paths)
}

#[cfg(unix)]
fn mode(meta: &fs::Metadata) -> io::Result<&'static [u8]> {
    use std::os::unix::fs::PermissionsExt;
    Ok(if meta.permissions().mode() & 0o100 == 0 {
        b"100644 "
    } else {
        b"100755 "
    })
}

#[cfg(not(unix))]
fn mode(_: &fs::Metadata) -> io::Result<&'static [u8]> {
    Err(invalid())
}

fn main() -> io::Result<()> {
    let args: Vec<_> = std::env::args().skip(1).collect();
    let workers = match args.first().map(String::as_str) {
        Some("1") => 1,
        Some("2") => 2,
        Some("4") => 4,
        _ => return Err(invalid()),
    };
    if let [_, flag, id] = args.as_slice() {
        if flag == "--serve-v1" && id.len() == 64 && id.bytes().all(|b| b.is_ascii_hexdigit()) {
            return serve(workers, id);
        }
    }
    let v1 = match args.as_slice() {
        [_] => None,
        [_, flag, run, id]
            if flag == "--v1"
                && run.len() == 32
                && id.len() == 64
                && run.bytes().chain(id.bytes()).all(|b| b.is_ascii_hexdigit()) =>
        {
            Some((run.as_str(), id.as_str()))
        }
        _ => return Err(invalid()),
    };
    let mut input = String::new();
    io::stdin().read_to_string(&mut input)?;
    scan(workers, &input, v1)
}

// No listener or cross-checkout cache. The host sends its scope once, then a
// new challenge per scan. EOF closes the worker when the owner disconnects.
fn serve(workers: usize, id: &str) -> io::Result<()> {
    let mut stream = io::stdin().lock();
    let mut header = [0; 4];
    stream.read_exact(&mut header)?;
    let len = u32::from_be_bytes(header) as usize;
    if !(1..=4092).contains(&len) {
        return Err(invalid());
    }
    let mut bytes = vec![0u8; len];
    stream.read_exact(&mut bytes)?;
    let patterns = std::str::from_utf8(&bytes).map_err(|_| invalid())?;
    let mut run = [0u8; 32];
    while stream.read(&mut run[..1])? != 0 {
        stream.read_exact(&mut run[1..])?;
        if !run.iter().all(u8::is_ascii_hexdigit) {
            return Err(invalid());
        }
        let token = std::str::from_utf8(&run).map_err(|_| invalid())?;
        scan(workers, patterns, Some((token, id)))?;
        io::stdout().flush()?;
    }
    Ok(())
}

fn scan(workers: usize, input: &str, v1: Option<(&str, &str)>) -> io::Result<()> {
    let entries: Vec<_> = input
        .strip_suffix('\0')
        .ok_or_else(invalid)?
        .split('\0')
        .collect();
    let paths = if v1.is_some() {
        selected(&entries)?
    } else {
        entries.into_iter().map(str::to_string).collect()
    };
    if paths.is_empty() || !paths.iter().all(|p| regular_path(p)) {
        return Err(invalid());
    }
    let mut result = Sha256::new();
    let mut listing = Sha256::new();
    let mut bytes = 0u64;
    thread::scope(|scope| -> io::Result<()> {
        let mut threads = Vec::new();
        for group in paths.chunks(paths.len().div_ceil(workers)) {
            threads.push(scope.spawn(move || -> io::Result<_> {
                let mut buf = vec![0; 64 * 1024];
                let mut rows = Vec::new();
                for name in group {
                    let meta = fs::symlink_metadata(name)?;
                    if !meta.is_file() {
                        return Err(invalid());
                    }
                    let mut stream = File::open(name)?;
                    let mut content = Sha256::new();
                    let mut size = 0u64;
                    loop {
                        let n = stream.read(&mut buf)?;
                        if n == 0 {
                            break;
                        }
                        size += n as u64;
                        content.update(&buf[..n]);
                    }
                    if size != meta.len() {
                        return Err(invalid());
                    }
                    rows.push((name, content.finalize(), size, meta));
                }
                Ok(rows)
            }));
        }
        for handle in threads {
            for (name, hash, size, meta) in handle.join().map_err(|_| invalid())?? {
                bytes = bytes.checked_add(size).ok_or_else(invalid)?;
                if v1.is_some() {
                    listing.update(mode(&meta)?);
                    listing.update(name.as_bytes());
                    listing.update([0]);
                }
                result.update(name.as_bytes());
                result.update([0]);
                result.update(hash);
            }
        }
        Ok(())
    })?;
    match v1 {
        Some((run, id)) => println!(
            "v1 {run} {id} {} {bytes} {:x} {:x} complete",
            paths.len(),
            listing.finalize(),
            result.finalize()
        ),
        None => println!("{} {:x}", paths.len(), result.finalize()),
    }
    Ok(())
}
