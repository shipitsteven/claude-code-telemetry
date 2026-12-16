// Python 3.12 sys.stdout layers (measured on a closed pipe): TextIOWrapper hands on its pending bytes once they
// reach 8192 (line-buffered on a TTY), into a BufferedWriter sized by fstat st_blksize. Same layers here, so a
// closed pipe fails at the same print and the same tags stay committed.
use crate::{Fail, R};
use std::io::{self, IsTerminal, Write};
use std::os::fd::AsFd;

const CHUNK: usize = 8192;

pub struct Out {
    pending: Vec<u8>,
    buffer: Vec<u8>,
    buffer_size: usize,
    line_buffering: bool,
}

impl Out {
    pub fn new() -> Self {
        let stdout = io::stdout();
        let blksize = stdout
            .as_fd()
            .try_clone_to_owned()
            .and_then(|fd| std::fs::File::from(fd).metadata())
            .map(|m| std::os::unix::fs::MetadataExt::blksize(&m) as usize)
            .unwrap_or(0);
        Out {
            pending: Vec::new(),
            buffer: Vec::new(),
            buffer_size: if blksize > 1 { blksize } else { CHUNK },
            line_buffering: stdout.is_terminal(),
        }
    }

    pub fn line(&mut self, s: &str) -> R<()> {
        self.write(s.as_bytes())?;
        self.write(b"\n")
    }

    fn write(&mut self, data: &[u8]) -> R<()> {
        self.pending.extend_from_slice(data);
        let needflush = self.line_buffering && data.iter().any(|&c| c == b'\n' || c == b'\r');
        if self.pending.len() >= CHUNK || needflush {
            self.write_pending()?;
        }
        if needflush {
            self.flush_buffer()?;
        }
        Ok(())
    }

    fn write_pending(&mut self) -> R<()> {
        let data = std::mem::take(&mut self.pending);
        if data.len() <= self.buffer_size - self.buffer.len() {
            self.buffer.extend_from_slice(&data);
            return Ok(());
        }
        self.flush_buffer()?;
        if data.len() > self.buffer_size {
            raw(&data)
        } else {
            self.buffer.extend_from_slice(&data);
            Ok(())
        }
    }

    fn flush_buffer(&mut self) -> R<()> {
        if !self.buffer.is_empty() {
            raw(&self.buffer)?;
            self.buffer.clear();
        }
        Ok(())
    }

    pub fn finish(&mut self) -> R<()> {
        self.write_pending()?;
        self.flush_buffer()
    }
}

fn raw(data: &[u8]) -> R<()> {
    let mut stdout = io::stdout().lock();
    stdout
        .write_all(data)
        .and_then(|()| stdout.flush())
        .map_err(|_| Fail::Stdout)
}
