//! The verified UnityFS v8 layout used by the fast conversion path.

use std::fs::File;
use std::io::{Read, Seek, SeekFrom, Write};

const INVALID: i32 = -2;
const FALLBACK: i32 = 1;
const IO_ERROR: i32 = -3;
pub const WORK_LIMIT: i32 = 4;
type Result<T> = std::result::Result<T, i32>;

fn align(position: usize) -> usize {
    (position + 15) & !15
}

struct Cursor<'a> {
    bytes: &'a [u8],
    pos: usize,
}

impl<'a> Cursor<'a> {
    fn take(&mut self, size: usize) -> Result<&'a [u8]> {
        let end = self.pos.checked_add(size).ok_or(INVALID)?;
        let bytes = self.bytes.get(self.pos..end).ok_or(INVALID)?;
        self.pos = end;
        Ok(bytes)
    }

    fn number<const N: usize>(&mut self) -> Result<[u8; N]> {
        Ok(self.take(N)?.try_into().map_err(|_| INVALID)?)
    }

    fn string(&mut self) -> Result<&'a [u8]> {
        let tail = self.bytes.get(self.pos..).ok_or(INVALID)?;
        let count = tail.iter().position(|&byte| byte == 0).ok_or(INVALID)?;
        let value = self.take(count)?;
        self.take(1)?;
        Ok(value)
    }
}

fn length(input: &mut Cursor<'_>, nibble: usize) -> Result<usize> {
    if nibble != 15 {
        return Ok(nibble);
    }
    let mut size = nibble;
    loop {
        let next = input.take(1)?[0];
        size = size.checked_add(next as usize).ok_or(INVALID)?;
        if next != 255 {
            return Ok(size);
        }
    }
}

fn decompress(encoded: &[u8], expanded: usize, algorithm: u16) -> Result<Vec<u8>> {
    if algorithm == 0 {
        return if encoded.len() == expanded {
            Ok(encoded.to_vec())
        } else {
            Err(INVALID)
        };
    }
    if !matches!(algorithm, 2..=4) {
        return Err(FALLBACK);
    }
    let mut input = Cursor {
        bytes: encoded,
        pos: 0,
    };
    let mut output = Vec::with_capacity(expanded);
    while input.pos < encoded.len() {
        let token = input.take(1)?[0];
        let token = if algorithm == 4 {
            token.rotate_left(4)
        } else {
            token
        };
        let literal_count = length(&mut input, (token >> 4) as usize)?;
        if literal_count > expanded - output.len() {
            return Err(INVALID);
        }
        output.extend_from_slice(input.take(literal_count)?);
        if input.pos == encoded.len() {
            break;
        }
        let bytes = input.number()?;
        let offset = if algorithm == 4 {
            u16::from_be_bytes(bytes)
        } else {
            u16::from_le_bytes(bytes)
        } as usize;
        let count = length(&mut input, (token & 15) as usize)? + 4;
        if offset == 0 || offset > output.len() || count > expanded - output.len() {
            return Err(INVALID);
        }
        if offset >= count {
            let start = output.len() - offset;
            output.extend_from_within(start..start + count);
        } else {
            for _ in 0..count {
                output.push(output[output.len() - offset]);
            }
        }
    }
    if output.len() != expanded {
        return Err(INVALID);
    }
    Ok(output)
}

struct Block {
    encoded: usize,
    compressed: usize,
    decoded: usize,
    expanded: usize,
    flags: u16,
    flag_offset: usize,
}

struct Archive {
    header: Vec<u8>,
    header_end: usize,
    fields: usize,
    flags: u32,
    info: Vec<u8>,
    blocks: Vec<Block>,
    serialized: Vec<(usize, usize)>,
}

fn read_range(input: &mut (impl Read + Seek), at: usize, size: usize) -> Result<Vec<u8>> {
    input
        .seek(SeekFrom::Start(at as u64))
        .map_err(|_| INVALID)?;
    let mut bytes = vec![0; size];
    input.read_exact(&mut bytes).map_err(|_| INVALID)?;
    Ok(bytes)
}

impl Archive {
    fn read(input: &mut (impl Read + Seek), file_size: usize, chunk_limit: usize) -> Result<Self> {
        let header = read_range(input, 0, file_size.min(256))?;
        if !header.starts_with(b"UnityFS\0") {
            return Err(FALLBACK);
        }
        let mut fields = Cursor {
            bytes: &header,
            pos: 8,
        };
        if u32::from_be_bytes(fields.number()?) != 8 {
            return Err(FALLBACK);
        }
        fields.string()?;
        if fields.string()? != b"2021.3.39f1" {
            return Err(FALLBACK);
        }
        let header_fields = fields.pos;
        if u64::from_be_bytes(fields.number()?) != file_size as u64 {
            return Err(INVALID);
        }
        let compressed = u32::from_be_bytes(fields.number()?) as usize;
        let expanded = u32::from_be_bytes(fields.number()?) as usize;
        let flags = u32::from_be_bytes(fields.number()?);
        if flags & !0x27f != 0 || flags & 0x40 == 0 {
            return Err(FALLBACK);
        }
        if expanded > chunk_limit || compressed > chunk_limit {
            return Err(WORK_LIMIT);
        }
        let header_end = align(fields.pos);
        let info_end = header_end.checked_add(compressed).ok_or(INVALID)?;
        if info_end > file_size {
            return Err(INVALID);
        }
        let info = decompress(
            &read_range(input, header_end, compressed)?,
            expanded,
            (flags & 63) as u16,
        )?;
        let mut index = Cursor {
            bytes: &info,
            pos: 16,
        };
        let block_count = u32::from_be_bytes(index.number()?) as usize;
        if block_count > info.len() / 10 {
            return Err(INVALID);
        }
        if block_count > chunk_limit / std::mem::size_of::<Block>() {
            return Err(WORK_LIMIT);
        }
        let mut encoded = if flags & 0x200 != 0 {
            align(info_end)
        } else {
            info_end
        };
        let mut decoded = 0usize;
        let mut blocks = Vec::with_capacity(block_count);
        for _ in 0..block_count {
            let expanded = u32::from_be_bytes(index.number()?) as usize;
            let compressed = u32::from_be_bytes(index.number()?) as usize;
            let flag_offset = index.pos;
            let flags = u16::from_be_bytes(index.number()?);
            if !matches!(flags & 63, 0 | 2..=4) {
                return Err(FALLBACK);
            }
            if (flags & 63 == 0 && expanded != compressed) || expanded == 0 || compressed == 0 {
                return Err(INVALID);
            }
            blocks.push(Block {
                encoded,
                compressed,
                decoded,
                expanded,
                flags,
                flag_offset,
            });
            encoded = encoded.checked_add(compressed).ok_or(INVALID)?;
            decoded = decoded.checked_add(expanded).ok_or(INVALID)?;
        }
        if encoded != file_size {
            return Err(INVALID);
        }
        let entry_count = u32::from_be_bytes(index.number()?);
        let mut serialized = Vec::new();
        for _ in 0..entry_count {
            let start =
                usize::try_from(u64::from_be_bytes(index.number()?)).map_err(|_| INVALID)?;
            let size = usize::try_from(u64::from_be_bytes(index.number()?)).map_err(|_| INVALID)?;
            let flags = u32::from_be_bytes(index.number()?);
            let name = index.string()?;
            if start > decoded || size > decoded - start {
                return Err(INVALID);
            }
            if flags & 4 != 0 {
                if serialized.len() >= chunk_limit / std::mem::size_of::<(usize, usize)>() {
                    return Err(WORK_LIMIT);
                }
                serialized.push((start, size));
            } else if !name.ends_with(b".resS") && !name.ends_with(b".resource") {
                return Err(FALLBACK);
            }
        }
        if index.pos != info.len() {
            return Err(FALLBACK);
        }
        Ok(Self {
            header,
            header_end,
            fields: header_fields,
            flags,
            info,
            blocks,
            serialized,
        })
    }

    fn has_camera(&self, input: &mut (impl Read + Seek), chunk_limit: usize) -> Result<bool> {
        let mut block_cache = (usize::MAX, Vec::new());
        for &(start, size) in &self.serialized {
            let mut read_prefix = |length: usize| -> Result<Vec<u8>> {
                if length > size {
                    return Err(INVALID);
                }
                if length > chunk_limit {
                    return Err(WORK_LIMIT);
                }
                let mut bytes = Vec::with_capacity(length);
                let first = self
                    .blocks
                    .partition_point(|block| block.decoded + block.expanded <= start);
                for (ordinal, block) in self.blocks.iter().enumerate().skip(first) {
                    if block.decoded >= start + length {
                        break;
                    }
                    if block_cache.0 != ordinal {
                        if block.compressed > chunk_limit || block.expanded > chunk_limit {
                            return Err(WORK_LIMIT);
                        }
                        block_cache.1 = Vec::new();
                        let encoded = read_range(input, block.encoded, block.compressed)?;
                        block_cache = (
                            ordinal,
                            decompress(&encoded, block.expanded, block.flags & 63)?,
                        );
                    }
                    let from = start.saturating_sub(block.decoded);
                    let to = (start + length - block.decoded).min(block.expanded);
                    bytes.extend_from_slice(&block_cache.1[from..to]);
                }
                if bytes.len() != length {
                    return Err(INVALID);
                }
                Ok(bytes)
            };
            let header = read_prefix(48)?;
            if u32::from_be_bytes(header[8..12].try_into().unwrap()) != 22 || header[16] != 0 {
                return Err(FALLBACK);
            }
            let metadata_size = u32::from_be_bytes(header[20..24].try_into().unwrap()) as usize;
            let declared_size = u64::from_be_bytes(header[24..32].try_into().unwrap());
            let data_start = u64::from_be_bytes(header[32..40].try_into().unwrap());
            if declared_size != size as u64 || data_start < (48 + metadata_size) as u64 {
                return Err(INVALID);
            }
            let bytes = read_prefix(48 + metadata_size)?;
            let mut metadata = Cursor {
                bytes: &bytes,
                pos: 48,
            };
            if metadata.string()? != b"2021.3.39f1" {
                return Err(FALLBACK);
            }
            metadata.take(4)?;
            let type_tree = metadata.take(1)?[0] != 0;
            let count = u32::from_le_bytes(metadata.number()?);
            for _ in 0..count {
                let class = i32::from_le_bytes(metadata.number()?);
                if class == 20 {
                    return Ok(true);
                }
                metadata.take(if class == 114 { 35 } else { 19 })?;
                if type_tree {
                    let nodes = u32::from_le_bytes(metadata.number()?) as usize;
                    let strings = u32::from_le_bytes(metadata.number()?) as usize;
                    metadata.take(
                        nodes
                            .checked_mul(32)
                            .and_then(|n| n.checked_add(strings))
                            .ok_or(INVALID)?,
                    )?;
                    let dependencies = u32::from_le_bytes(metadata.number()?) as usize;
                    metadata.take(dependencies.checked_mul(4).ok_or(INVALID)?)?;
                }
            }
        }
        Ok(false)
    }
}

pub fn inspect(mut file: File, size: usize, chunk_limit: usize) -> Result<bool> {
    Archive::read(&mut file, size, chunk_limit)?.has_camera(&mut file, chunk_limit)
}

pub fn transcode(
    input: &mut File,
    size: usize,
    chunk_limit: usize,
    write: &mut impl Write,
    mut hash_source: impl FnMut(&[u8]),
) -> Result<bool> {
    let mut archive = Archive::read(input, size, chunk_limit)?;
    if archive.has_camera(input, chunk_limit)? {
        return Err(3);
    }
    input.seek(SeekFrom::Start(0)).map_err(|_| IO_ERROR)?;
    let mut buffer = vec![0; 256 * 1024];
    if !archive.blocks.iter().any(|block| block.flags & 63 == 4)
        && matches!(archive.flags & 63, 0 | 2 | 3)
    {
        copy_range(input, size, write, &mut buffer, &mut hash_source)?;
        return Ok(false);
    }
    for block in &archive.blocks {
        if block.flags & 63 == 4 {
            if block.compressed > chunk_limit {
                return Err(WORK_LIMIT);
            }
            let flags = (block.flags & !63) | 2;
            archive.info[block.flag_offset..block.flag_offset + 2]
                .copy_from_slice(&flags.to_be_bytes());
        }
    }
    let new_end = archive.header_end + archive.info.len();
    let new_blocks = if archive.flags & 0x200 != 0 {
        align(new_end)
    } else {
        new_end
    };
    let old_blocks = archive.blocks.first().map_or(size, |block| block.encoded);
    let new_size = new_blocks.checked_add(size - old_blocks).ok_or(INVALID)?;
    let fields = archive.fields;
    let info_size = (archive.info.len() as u32).to_be_bytes();
    let header = &mut archive.header;
    header[fields..fields + 8].copy_from_slice(&(new_size as u64).to_be_bytes());
    header[fields + 8..fields + 12].copy_from_slice(&info_size);
    header[fields + 16..fields + 20].copy_from_slice(&(archive.flags & !63).to_be_bytes());
    write
        .write_all(header.get(..archive.header_end).ok_or(INVALID)?)
        .map_err(|_| IO_ERROR)?;
    write.write_all(&archive.info).map_err(|_| IO_ERROR)?;
    write
        .write_all(&[0; 15][..new_blocks - new_end])
        .map_err(|_| IO_ERROR)?;
    copy_range(
        input,
        old_blocks,
        &mut std::io::sink(),
        &mut buffer,
        &mut hash_source,
    )?;
    let mut encoded = Vec::new();
    for block in &archive.blocks {
        if block.flags & 63 == 4 {
            encoded.resize(block.compressed, 0);
            input.read_exact(&mut encoded).map_err(|_| IO_ERROR)?;
            hash_source(&encoded);
            super::translate_block(&mut encoded, block.expanded)?;
            write.write_all(&encoded).map_err(|_| IO_ERROR)?;
        } else {
            copy_range(
                input,
                block.compressed,
                write,
                &mut buffer,
                &mut hash_source,
            )?;
        }
    }
    Ok(true)
}

fn copy_range(
    input: &mut File,
    mut size: usize,
    output: &mut impl Write,
    buffer: &mut [u8],
    hash_source: &mut impl FnMut(&[u8]),
) -> Result<()> {
    while size > 0 {
        let count = size.min(buffer.len());
        let chunk = &mut buffer[..count];
        input.read_exact(chunk).map_err(|_| IO_ERROR)?;
        hash_source(chunk);
        output.write_all(chunk).map_err(|_| IO_ERROR)?;
        size -= count;
    }
    Ok(())
}
