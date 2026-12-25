// Native in-place LZ4AK block header/token translator.
//
// Algorithm adapted from Ark-Unpacker (BSD-3-Clause, Harry Huang) / MooncellWiki UnityPy:
// swaps the 4-bit literal/match nibbles of each sequence token and byte-swaps the
// 16-bit big-endian match offset to standard little-endian LZ4 block format.
//
// Safety contract for callers:
// - `data` must point to a writable buffer of at least `compressed_size` bytes.
// - No references outlive the call; the function is pure and thread-safe.

mod bundle_digest;
mod unityfs;

use std::fs::{File, OpenOptions};
use std::io::{Read, Seek, SeekFrom, Write};
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::path::Path;
use std::{slice, thread};

const INTERNAL_ERROR: i32 = -5;
// Directory, offsets, serialized metadata and block scratch share each worker's allowance.
const PARALLEL_CHUNK_LIMIT: usize = 1024 * 1024;
const SERIAL_CHUNK_LIMIT: usize = 8 * PARALLEL_CHUNK_LIMIT;

fn ffi(action: impl FnOnce() -> i32) -> i32 {
    catch_unwind(AssertUnwindSafe(action)).unwrap_or(INTERNAL_ERROR)
}

#[inline]
fn read_extra_length(data: &[u8], ip: &mut usize) -> Result<usize, i32> {
    let mut extra: usize = 0;
    while *ip < data.len() {
        let b = data[*ip];
        *ip += 1;
        extra = extra.saturating_add(b as usize);
        if b != 0xFF {
            return Ok(extra);
        }
    }
    Err(-2)
}

/// Translates an LZ4AK compressed block in-place into a standard LZ4 block.
/// Returns 0 on success, -1 on null pointer, -2 on truncated input.
#[no_mangle]
pub unsafe extern "C" fn lz4ak_fix_inplace(
    data: *mut u8,
    compressed_size: usize,
    uncompressed_size: usize,
) -> i32 {
    ffi(|| {
        if data.is_null() {
            return -1;
        }
        if compressed_size > isize::MAX as usize {
            return -1;
        }
        if compressed_size == 0 || uncompressed_size == 0 {
            return 0;
        }
        match translate_block(
            slice::from_raw_parts_mut(data, compressed_size),
            uncompressed_size,
        ) {
            Ok(()) => 0,
            Err(code) => code,
        }
    })
}

fn translate_block(buf: &mut [u8], uncompressed_size: usize) -> Result<(), i32> {
    let compressed_size = buf.len();
    let mut ip: usize = 0;
    let mut op: usize = 0;

    while ip < compressed_size {
        let token = buf[ip];
        let mut literal_length = (token & 0x0F) as usize;
        let mut match_length = ((token >> 4) & 0x0F) as usize;
        buf[ip] = ((literal_length as u8) << 4) | (match_length as u8);
        ip += 1;

        if literal_length == 0x0F {
            literal_length = literal_length.saturating_add(read_extra_length(buf, &mut ip)?);
        }
        ip = ip.saturating_add(literal_length);
        op = op.saturating_add(literal_length);
        if ip > compressed_size || op > uncompressed_size {
            return Err(-2);
        }
        if ip == compressed_size {
            break;
        }
        if ip + 1 >= compressed_size {
            return Err(-2);
        }

        let hi = buf[ip];
        let lo = buf[ip + 1];
        let offset = u16::from_be_bytes([hi, lo]) as usize;
        if offset == 0 || offset > op {
            return Err(-2);
        }
        buf[ip] = lo;
        buf[ip + 1] = hi;
        ip += 2;

        if match_length == 0x0F {
            match_length = match_length.saturating_add(read_extra_length(buf, &mut ip)?);
        }
        match_length = match_length.saturating_add(4);
        op = op.saturating_add(match_length);
        if op >= uncompressed_size {
            return Err(-2);
        }
    }
    if op == uncompressed_size {
        Ok(())
    } else {
        Err(-2)
    }
}

unsafe fn path_from_utf8<'a>(data: *const u8, len: usize) -> Result<&'a Path, i32> {
    if data.is_null() || len == 0 || len > isize::MAX as usize {
        return Err(-1);
    }
    let bytes = slice::from_raw_parts(data, len);
    Ok(Path::new(std::str::from_utf8(bytes).map_err(|_| -1)?))
}

fn open_source(path: &Path) -> std::io::Result<File> {
    let mut options = OpenOptions::new();
    options.read(true);
    #[cfg(windows)]
    {
        use std::os::windows::fs::OpenOptionsExt;
        options.share_mode(7);
    }
    options.open(path)
}

/// Returns 1 for layouts requiring the compatibility path and a negative code on error.
#[no_mangle]
pub unsafe extern "C" fn unityfs_inspect_camera_file(
    path: *const u8,
    len: usize,
    has_camera: *mut u8,
    standard: *mut u8,
) -> i32 {
    ffi(|| {
        if has_camera.is_null() || standard.is_null() {
            return -1;
        }
        let inspect = || {
            let file = open_source(path_from_utf8(path, len)?).map_err(|_| -3)?;
            let size = usize::try_from(file.metadata().map_err(|_| -3)?.len()).map_err(|_| 1)?;
            unityfs::inspect(file, size, SERIAL_CHUNK_LIMIT)
        };
        *has_camera = 0;
        *standard = 0;
        match inspect() {
            Ok(camera) => {
                *has_camera = u8::from(camera);
                *standard = 1;
                0
            }
            Err(unityfs::WORK_LIMIT) => 1,
            Err(code) => code,
        }
    })
}

struct Output<'a> {
    path: &'a Path,
    file: Option<File>,
    digest: bundle_digest::Digest<8>,
    size: u64,
    complete: bool,
}

impl Drop for Output<'_> {
    fn drop(&mut self) {
        if !self.complete && self.file.take().is_some() {
            let _ = std::fs::remove_file(self.path);
        }
    }
}

impl Write for Output<'_> {
    fn write(&mut self, bytes: &[u8]) -> std::io::Result<usize> {
        let file = match &mut self.file {
            Some(file) => file,
            slot => slot.insert(
                OpenOptions::new()
                    .write(true)
                    .create_new(true)
                    .open(self.path)?,
            ),
        };
        file.write_all(bytes)?;
        self.digest.update(bytes);
        self.size += bytes.len() as u64;
        Ok(bytes.len())
    }

    fn flush(&mut self) -> std::io::Result<()> {
        self.file.as_mut().map_or(Ok(()), Write::flush)
    }
}

/// The caller provides writable digest buffers of exactly 64 bytes.
/// A null expected MD5 skips MD5; a zero expected size skips the size comparison.
/// Return values: 0 transcoded, 2 copied unchanged, 1 compatibility path, -4 identity mismatch.
#[no_mangle]
pub unsafe extern "C" fn unityfs_transcode_file(
    src: *const u8,
    src_len: usize,
    dst: *const u8,
    dst_len: usize,
    expected_md5: *const u8,
    expected_size: u64,
    source_sha: *mut u8,
    out_size: *mut u64,
    output_sha: *mut u8,
    has_camera: *mut u8,
) -> i32 {
    match transcode_file(
        src,
        src_len,
        dst,
        dst_len,
        expected_md5,
        expected_size,
        source_sha,
        out_size,
        output_sha,
        has_camera,
        SERIAL_CHUNK_LIMIT,
    ) {
        unityfs::WORK_LIMIT => 1,
        status => status,
    }
}

unsafe fn transcode_file(
    src: *const u8,
    src_len: usize,
    dst: *const u8,
    dst_len: usize,
    expected_md5: *const u8,
    expected_size: u64,
    source_sha: *mut u8,
    out_size: *mut u64,
    output_sha: *mut u8,
    has_camera: *mut u8,
    chunk_limit: usize,
) -> i32 {
    ffi(|| {
        if source_sha.is_null()
            || out_size.is_null()
            || output_sha.is_null()
            || has_camera.is_null()
        {
            return -1;
        }
        *has_camera = 0;
        *out_size = 0;
        let action = || {
            let source = path_from_utf8(src, src_len)?;
            let destination = path_from_utf8(dst, dst_len)?;
            let mut file = open_source(source).map_err(|_| -3)?;
            let before = file.metadata().map_err(|_| -3)?;
            if expected_size != 0 && before.len() != expected_size {
                return Err(-4);
            }
            let size = usize::try_from(before.len()).map_err(|_| 1)?;
            let mut sha = bundle_digest::sha256();
            let mut md5 = bundle_digest::md5();
            let mut hash_source = |chunk: &[u8]| {
                sha.update(chunk);
                if !expected_md5.is_null() {
                    md5.update(chunk);
                }
            };
            let mut output = Output {
                path: destination,
                file: None,
                digest: bundle_digest::sha256(),
                size: 0,
                complete: false,
            };
            let result =
                unityfs::transcode(&mut file, size, chunk_limit, &mut output, &mut hash_source);
            if matches!(result, Err(1 | 3)) && !expected_md5.is_null() {
                file.seek(SeekFrom::Start(0)).map_err(|_| -3)?;
                let mut buffer = vec![0; 256 * 1024];
                let mut remaining = size;
                while remaining > 0 {
                    let count = remaining.min(buffer.len());
                    file.read_exact(&mut buffer[..count]).map_err(|_| -4)?;
                    hash_source(&buffer[..count]);
                    remaining -= count;
                }
            }
            let after = file.metadata().map_err(|_| -3)?;
            if before.len() != after.len() || before.modified().ok() != after.modified().ok() {
                return Err(-4);
            }
            if !expected_md5.is_null() && (result.is_ok() || matches!(result, Err(1 | 3))) {
                let mut actual = [0; 32];
                md5.hex(true, &mut actual);
                if !actual.eq_ignore_ascii_case(slice::from_raw_parts(expected_md5, 32)) {
                    return Err(-4);
                }
            }
            match result {
                Ok(changed) => {
                    output.flush().map_err(|_| -3)?;
                    sha.hex(false, slice::from_raw_parts_mut(source_sha, 64));
                    *out_size = output.size;
                    std::mem::replace(&mut output.digest, bundle_digest::sha256())
                        .hex(false, slice::from_raw_parts_mut(output_sha, 64));
                    output.complete = true;
                    Ok(if changed { 0 } else { 2 })
                }
                Err(code) => {
                    if code == 3 {
                        *has_camera = 1;
                    }
                    Err(if code == 3 { 1 } else { code })
                }
            }
        };
        action().unwrap_or_else(|code| code)
    })
}

#[repr(C)]
pub struct TranscodeJob {
    src: *const u8,
    src_len: usize,
    dst: *const u8,
    dst_len: usize,
    expected_md5: *const u8,
    expected_size: u64,
    source_sha: [u8; 64],
    out_size: u64,
    output_sha: [u8; 64],
    has_camera: u8,
    status: i32,
}

// Path and MD5 buffers remain read-only and valid through the joined batch.
unsafe impl Send for TranscodeJob {}

impl TranscodeJob {
    unsafe fn convert(&mut self, chunk_limit: usize) -> i32 {
        transcode_file(
            self.src,
            self.src_len,
            self.dst,
            self.dst_len,
            self.expected_md5,
            self.expected_size,
            self.source_sha.as_mut_ptr(),
            &mut self.out_size,
            self.output_sha.as_mut_ptr(),
            &mut self.has_camera,
            chunk_limit,
        )
    }
}

/// Jobs and their destination paths are distinct and exclusively owned by the caller.
#[no_mangle]
pub unsafe extern "C" fn unityfs_transcode_batch(
    jobs: *mut TranscodeJob,
    count: usize,
    max_threads: usize,
) -> i32 {
    ffi(|| {
        if count == 0 {
            return 0;
        }
        if jobs.is_null()
            || max_threads == 0
            || count > isize::MAX as usize / std::mem::size_of::<TranscodeJob>()
        {
            return -1;
        }
        let jobs = slice::from_raw_parts_mut(jobs, count);
        let workers = max_threads.min(8).min(count);
        thread::scope(|scope| {
            for group in jobs.chunks_mut(count.div_ceil(workers)) {
                scope.spawn(move || {
                    for job in group {
                        job.status = job.convert(PARALLEL_CHUNK_LIMIT);
                    }
                });
            }
        });
        for job in jobs
            .iter_mut()
            .filter(|job| job.status == unityfs::WORK_LIMIT)
        {
            job.status = match job.convert(SERIAL_CHUNK_LIMIT) {
                unityfs::WORK_LIMIT => 1,
                status => status,
            };
        }
        0
    })
}
