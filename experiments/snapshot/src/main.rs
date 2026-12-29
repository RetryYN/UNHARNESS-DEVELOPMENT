// Offline research tool for an immutable, UTF-8 export. No execution, policy or writes.
#![forbid(unsafe_code)]
use sha2::{Digest, Sha256};
use std::{
    env, fs,
    io::{self, Read},
    path::{Path, PathBuf},
    thread,
};

const CHUNK: usize = 8 * 1024 * 1024;

enum Item {
    Directory(String),
    Link(String, String),
    File(String, PathBuf, u64),
}

fn require(ok: bool) -> io::Result<()> {
    if ok {
        Ok(())
    } else {
        Err(io::Error::other("unsupported or changing input"))
    }
}

fn label(p: &Path) -> io::Result<String> {
    let s = p
        .to_str()
        .ok_or_else(|| io::Error::other("non-UTF8 path"))?;
    require(!s.contains(['\n', '\r']))?;
    Ok(s.to_owned())
}

fn collect(dir: &Path, rel: &str, items: &mut Vec<Item>) -> io::Result<()> {
    items.push(Item::Directory(rel.to_owned()));
    let mut names = Vec::new();
    for entry in fs::read_dir(dir)? {
        let name = label(Path::new(&entry?.file_name()))?;
        require(name != ".git" && !name.contains('\\'))?;
        names.push(name);
    }
    // JS default string order follows UTF-16 code units.
    names.sort_by(|a, b| a.encode_utf16().cmp(b.encode_utf16()));
    for name in names {
        let path = dir.join(&name);
        let key = if rel.is_empty() {
            name
        } else {
            format!("{rel}/{name}")
        };
        let meta = path.symlink_metadata()?;
        if meta.is_symlink() {
            items.push(Item::Link(key, label(&fs::read_link(path)?)?));
        } else if meta.is_dir() {
            collect(&path, &key, items)?;
        } else {
            require(meta.is_file())?;
            items.push(Item::File(key, path, meta.len()));
        }
    }
    Ok(())
}

fn record(entry: &Item, buf: &mut [u8]) -> io::Result<String> {
    Ok(match entry {
        Item::Directory(key) => format!("dir:{key}"),
        Item::Link(key, target) => format!("link:{key}:{target}"),
        Item::File(key, path, size) => {
            let mut f = fs::File::open(path)?;
            let mut h = Sha256::new();
            let mut n = 0;
            loop {
                match f.read(buf) {
                    Ok(0) => break,
                    Ok(len) => {
                        h.update(&buf[..len]);
                        n += len as u64;
                    }
                    Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
                    Err(e) => return Err(e),
                }
            }
            require(n == *size)?;
            format!("file:{key}:{:x}", h.finalize())
        }
    })
}

fn fingerprint(root: &Path, workers: usize) -> io::Result<String> {
    require(root.symlink_metadata()?.is_dir())?;
    let mut entries = Vec::new();
    collect(root, "", &mut entries)?;
    let mut count = 0u64;
    let mut bytes = 0u64;
    for e in &entries {
        if let Item::File(_, _, size) = e {
            count += 1;
            bytes += size;
        }
    }
    require(count > 0)?;
    let mut result = Vec::new();
    thread::scope(|s| -> io::Result<()> {
        let mut handles = Vec::new();
        for batch in entries.chunks(entries.len().div_ceil(workers)) {
            handles.push(s.spawn(move || {
                let mut buf = vec![0u8; CHUNK];
                batch
                    .iter()
                    .map(|e| record(e, &mut buf))
                    .collect::<io::Result<Vec<_>>>()
            }));
        }
        // Merge in traversal order even if workers complete out of order.
        for h in handles {
            result.extend(h.join().map_err(|_| io::Error::other("worker failed"))??);
        }
        Ok(())
    })?;
    let hash = Sha256::digest(result.join("\n").as_bytes());
    Ok(format!("{count} {bytes} {hash:x}"))
}

fn main() -> io::Result<()> {
    let args: Vec<_> = env::args_os().collect();
    // Preserve the original comparison interface. Only the caller knows which
    // export is expected; these identifiers correlate observations, not authority.
    let (base, prefix) = match args.len() {
        3 => (1, String::new()),
        6 if args[1] == "--v1" => {
            let run = args[2].to_str().unwrap_or_default();
            let input = args[3].to_str().unwrap_or_default();
            require(
                (1..=64).contains(&run.len())
                    && run.bytes().all(|c| c.is_ascii_alphanumeric() || c == b'-'),
            )?;
            require(input.len() == 64 && input.bytes().all(|c| c.is_ascii_hexdigit()))?;
            (4, format!("snapshot/v1 {run} {input} complete "))
        }
        _ => return Err(io::Error::other("expected [--v1 run input] root workers")),
    };
    let n = match args[base + 1].to_str() {
        Some("1") => 1,
        Some("2") => 2,
        Some("4") => 4,
        _ => return Err(io::Error::other("workers: 1, 2 or 4")),
    };
    println!("{prefix}{}", fingerprint(Path::new(&args[base]), n)?);
    Ok(())
}
