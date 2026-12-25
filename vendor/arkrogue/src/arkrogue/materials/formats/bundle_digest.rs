//! Streaming block digests for source and output identity (RFC 1321, FIPS 180-4).

pub struct Digest<const N: usize> {
    state: [u32; N],
    compress: fn(&mut [u32; N], &[u8; 64]),
    tail: [u8; 64],
    size: u64,
}

impl<const N: usize> Digest<N> {
    fn new(state: [u32; N], compress: fn(&mut [u32; N], &[u8; 64])) -> Self {
        Self {
            state,
            compress,
            tail: [0; 64],
            size: 0,
        }
    }

    pub fn update(&mut self, mut bytes: &[u8]) {
        let used = (self.size % 64) as usize;
        self.size += bytes.len() as u64;
        if used != 0 {
            let length = (64 - used).min(bytes.len());
            self.tail[used..used + length].copy_from_slice(&bytes[..length]);
            if used + length < 64 {
                return;
            }
            (self.compress)(&mut self.state, &self.tail);
            bytes = &bytes[length..];
        }
        let mut blocks = bytes.chunks_exact(64);
        for block in &mut blocks {
            (self.compress)(&mut self.state, block.try_into().unwrap());
        }
        self.tail[..blocks.remainder().len()].copy_from_slice(blocks.remainder());
    }

    fn finish(mut self, little_endian: bool) -> [u32; N] {
        let used = (self.size % 64) as usize;
        let pad = if used < 56 { 56 - used } else { 120 - used };
        let bits = self.size.wrapping_mul(8);
        let mut padding = [0u8; 64];
        padding[0] = 0x80;
        self.update(&padding[..pad]);
        self.update(&if little_endian {
            bits.to_le_bytes()
        } else {
            bits.to_be_bytes()
        });
        self.state
    }

    pub fn hex(self, little_endian: bool, output: &mut [u8]) {
        const HEX: &[u8] = b"0123456789abcdef";
        for (word, slot) in self
            .finish(little_endian)
            .iter()
            .zip(output.chunks_exact_mut(8))
        {
            let bytes = if little_endian {
                word.to_le_bytes()
            } else {
                word.to_be_bytes()
            };
            for (byte, pair) in bytes.iter().zip(slot.chunks_exact_mut(2)) {
                pair[0] = HEX[(byte >> 4) as usize];
                pair[1] = HEX[(byte & 15) as usize];
            }
        }
    }
}

pub fn md5() -> Digest<4> {
    Digest::new([0x67452301, 0xefcdab89, 0x98badcfe, 0x10325476], md5_block)
}

fn md5_block(state: &mut [u32; 4], bytes: &[u8; 64]) {
    const K: [u32; 64] = [
        0xd76aa478, 0xe8c7b756, 0x242070db, 0xc1bdceee, 0xf57c0faf, 0x4787c62a, 0xa8304613,
        0xfd469501, 0x698098d8, 0x8b44f7af, 0xffff5bb1, 0x895cd7be, 0x6b901122, 0xfd987193,
        0xa679438e, 0x49b40821, 0xf61e2562, 0xc040b340, 0x265e5a51, 0xe9b6c7aa, 0xd62f105d,
        0x02441453, 0xd8a1e681, 0xe7d3fbc8, 0x21e1cde6, 0xc33707d6, 0xf4d50d87, 0x455a14ed,
        0xa9e3e905, 0xfcefa3f8, 0x676f02d9, 0x8d2a4c8a, 0xfffa3942, 0x8771f681, 0x6d9d6122,
        0xfde5380c, 0xa4beea44, 0x4bdecfa9, 0xf6bb4b60, 0xbebfbc70, 0x289b7ec6, 0xeaa127fa,
        0xd4ef3085, 0x04881d05, 0xd9d4d039, 0xe6db99e5, 0x1fa27cf8, 0xc4ac5665, 0xf4292244,
        0x432aff97, 0xab9423a7, 0xfc93a039, 0x655b59c3, 0x8f0ccc92, 0xffeff47d, 0x85845dd1,
        0x6fa87e4f, 0xfe2ce6e0, 0xa3014314, 0x4e0811a1, 0xf7537e82, 0xbd3af235, 0x2ad7d2bb,
        0xeb86d391,
    ];
    const SHIFT: [[u32; 4]; 4] = [
        [7, 12, 17, 22],
        [5, 9, 14, 20],
        [4, 11, 16, 23],
        [6, 10, 15, 21],
    ];
    let mut words = [0; 16];
    for (word, chunk) in words.iter_mut().zip(bytes.chunks_exact(4)) {
        *word = u32::from_le_bytes(chunk.try_into().unwrap());
    }
    let [mut a, mut b, mut c, mut d] = *state;
    for (step, constant) in K.iter().enumerate() {
        let (value, index) = match step / 16 {
            0 => ((b & c) | (!b & d), step),
            1 => ((b & d) | (c & !d), (5 * step + 1) % 16),
            2 => (b ^ c ^ d, (3 * step + 5) % 16),
            _ => (c ^ (b | !d), (7 * step) % 16),
        };
        let next = b.wrapping_add(
            a.wrapping_add(value)
                .wrapping_add(*constant)
                .wrapping_add(words[index])
                .rotate_left(SHIFT[step / 16][step % 4]),
        );
        (a, b, c, d) = (d, next, b, c);
    }
    for (word, value) in state.iter_mut().zip([a, b, c, d]) {
        *word = word.wrapping_add(value);
    }
}

pub fn sha256() -> Digest<8> {
    Digest::new(
        [
            0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab,
            0x5be0cd19,
        ],
        sha256_block,
    )
}

fn sha256_block(state: &mut [u32; 8], bytes: &[u8; 64]) {
    const K: [u32; 64] = [
        0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4,
        0xab1c5ed5, 0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe,
        0x9bdc06a7, 0xc19bf174, 0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f,
        0x4a7484aa, 0x5cb0a9dc, 0x76f988da, 0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7,
        0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967, 0x27b70a85, 0x2e1b2138, 0x4d2c6dfc,
        0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85, 0xa2bfe8a1, 0xa81a664b,
        0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070, 0x19a4c116,
        0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
        0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7,
        0xc67178f2,
    ];
    let mut words = [0u32; 64];
    for (word, chunk) in words.iter_mut().zip(bytes.chunks_exact(4)) {
        *word = u32::from_be_bytes(chunk.try_into().unwrap());
    }
    for i in 16..64 {
        let a = words[i - 15];
        let b = words[i - 2];
        words[i] = words[i - 16]
            .wrapping_add(a.rotate_right(7) ^ a.rotate_right(18) ^ (a >> 3))
            .wrapping_add(words[i - 7])
            .wrapping_add(b.rotate_right(17) ^ b.rotate_right(19) ^ (b >> 10));
    }
    let [mut a, mut b, mut c, mut d, mut e, mut f, mut g, mut h] = *state;
    for (word, constant) in words.iter().zip(K) {
        let major = (a & b) ^ (a & c) ^ (b & c);
        let choose = (e & f) ^ (!e & g);
        let t1 = h
            .wrapping_add(e.rotate_right(6) ^ e.rotate_right(11) ^ e.rotate_right(25))
            .wrapping_add(choose)
            .wrapping_add(constant)
            .wrapping_add(*word);
        let t2 = (a.rotate_right(2) ^ a.rotate_right(13) ^ a.rotate_right(22)).wrapping_add(major);
        (a, b, c, d, e, f, g, h) = (t1.wrapping_add(t2), a, b, c, d.wrapping_add(t1), e, f, g);
    }
    for (word, value) in state.iter_mut().zip([a, b, c, d, e, f, g, h]) {
        *word = word.wrapping_add(value);
    }
}
