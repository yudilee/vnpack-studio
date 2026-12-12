use serde::Deserialize;
use std::fs::File;
use std::io::{Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};

#[derive(Clone, Debug)]
pub struct V1Asset {
    pub name: String,
    pub w: u16,
    pub h: u16,
    pub format: u8, // 0=raw, 1=packbits, 2=4-level grayscale (3 PackBits planes)
    pub off: u32,
    pub len: u32,
    pub mask_off: u32,
    pub mask_len: u32,
}

#[derive(Clone, Debug, Default, Deserialize)]
pub struct V1Meta {
    #[serde(default)]
    pub title: String,
    #[serde(default)]
    pub generator: String,
    #[serde(default)]
    pub warnings: Vec<String>,
    #[serde(default)]
    pub dropped: Vec<String>,
    #[serde(default)]
    pub refused: Vec<String>,
}

#[derive(Clone, Debug)]
pub struct V2ImageEntry {
    pub name: String,
    pub w: u16,
    pub h: u16,
    pub format: u8,
    pub align: u8, // 0=center, 1=left, 2=right
    pub data_off: u32,
    pub data_len: u32,
}

#[derive(Clone, Debug)]
pub struct V2SceneSummary {
    pub name: String,
    pub entry_pc: u32,
    pub label_count: u16,
}

#[derive(Clone, Debug)]
pub enum PackInfo {
    V1 {
        screen_w: u16,
        screen_h: u16,
        band_y: u16,
        band_h: u16,
        insn_count: u32,
        choice_count: u32,
        str_count: usize,
        has_grayscale: bool,
        assets: Vec<V1Asset>,
        meta: V1Meta,
    },
    V2 {
        title: String,
        author: String,
        insn_count: u32,
        expr_count: u32,
        str_count: u32,
        scene_count: u32,
        var_count: u32,
        has_stats_scene: bool,
        scenes: Vec<V2SceneSummary>,
        images: Vec<V2ImageEntry>,
    },
}

pub struct LoadedPack {
    pub path: PathBuf,
    pub file_size: u64,
    pub info: PackInfo,
}

fn rd16(b: &[u8], off: usize) -> u16 {
    u16::from_le_bytes([b[off], b[off + 1]])
}

fn rd32(b: &[u8], off: usize) -> u32 {
    u32::from_le_bytes([b[off], b[off + 1], b[off + 2], b[off + 3]])
}

fn read_at(f: &mut File, off: u64, len: usize) -> Result<Vec<u8>, String> {
    f.seek(SeekFrom::Start(off))
        .map_err(|e| format!("seek {off}: {e}"))?;
    let mut buf = vec![0u8; len];
    f.read_exact(&mut buf)
        .map_err(|e| format!("read {len} bytes at {off}: {e}"))?;
    Ok(buf)
}

pub fn unpackbits(src: &[u8], expected: usize) -> Result<Vec<u8>, String> {
    let mut out = Vec::with_capacity(expected);
    let mut i = 0usize;
    while i < src.len() && out.len() < expected {
        let ctrl = src[i];
        i += 1;
        if ctrl < 128 {
            let count = usize::from(ctrl) + 1;
            let room = expected - out.len();
            let take = count.min(room);
            if i + take > src.len() {
                return Err("PackBits literal truncated".into());
            }
            out.extend_from_slice(&src[i..i + take]);
            i += count;
        } else if ctrl > 128 {
            let count = 257 - usize::from(ctrl);
            if i >= src.len() {
                return Err("PackBits repeat byte missing".into());
            }
            let val = src[i];
            i += 1;
            let room = expected - out.len();
            let take = count.min(room);
            out.resize(out.len() + take, val);
        }
    }
    if out.len() < expected {
        return Err(format!(
            "PackBits decoded {} bytes, expected {}",
            out.len(),
            expected
        ));
    }
    Ok(out)
}

fn read_v1_strings(f: &mut File, str_off: u32, str_len: u32) -> Result<Vec<String>, String> {
    let raw = read_at(f, u64::from(str_off), str_len as usize)?;
    if raw.len() < 4 {
        return Err("v1 string table truncated".into());
    }
    let count = rd32(&raw, 0) as usize;
    let table_bytes = 4 + count * 8;
    if table_bytes > raw.len() {
        return Err("v1 string offsets overrun section".into());
    }
    let mut out = Vec::with_capacity(count);
    for idx in 0..count {
        let off = rd32(&raw, 4 + idx * 8) as usize;
        let ln = rd32(&raw, 4 + idx * 8 + 4) as usize;
        let start = table_bytes + off;
        if start + ln > raw.len() {
            return Err(format!("v1 string {idx} out of bounds"));
        }
        out.push(String::from_utf8_lossy(&raw[start..start + ln]).into_owned());
    }
    Ok(out)
}

fn read_v2_str(
    f: &mut File,
    str_count: u32,
    str_off: u32,
    str_data_len: u32,
    str_data_off: u32,
    idx: u32,
) -> Result<String, String> {
    if idx >= str_count {
        return Err(format!("v2 string {idx} >= {str_count}"));
    }
    let pair = read_at(f, u64::from(str_off) + u64::from(idx) * 4, 8)?;
    let a = rd32(&pair, 0);
    let b = rd32(&pair, 4);
    if b < a || b > str_data_len {
        return Err(format!("v2 string {idx} bounds invalid"));
    }
    if b == a {
        return Ok(String::new());
    }
    let bytes = read_at(f, u64::from(str_data_off) + u64::from(a), (b - a) as usize)?;
    Ok(String::from_utf8_lossy(&bytes).into_owned())
}

impl LoadedPack {
    pub fn open(path: &Path) -> Result<Self, String> {
        let mut f = File::open(path).map_err(|e| format!("Cannot open {}: {e}", path.display()))?;
        let file_size = f
            .metadata()
            .map_err(|e| format!("stat {}: {e}", path.display()))?
            .len();
        if file_size < 64 {
            return Err("File shorter than 64-byte VNPK header".into());
        }
        let hdr = read_at(&mut f, 0, 72.min(file_size as usize))?;
        if &hdr[0..4] != b"VNPK" {
            return Err("Not a .vnpack file (missing VNPK magic)".into());
        }
        let version = rd16(&hdr, 4);
        match version {
            1 => {
                let str_off = rd32(&hdr, 8);
                let str_len = rd32(&hdr, 12);
                let _code_off = rd32(&hdr, 16);
                let code_len = rd32(&hdr, 20);
                let asset_off = rd32(&hdr, 24);
                let _asset_len = rd32(&hdr, 28);
                let asset_count = rd32(&hdr, 32);
                let _choice_off = rd32(&hdr, 36);
                let _choice_len = rd32(&hdr, 40);
                let choice_count = rd32(&hdr, 44);
                let meta_off = rd32(&hdr, 48);
                let meta_len = rd32(&hdr, 52);
                let screen_w = rd16(&hdr, 56);
                let screen_h = rd16(&hdr, 58);
                let band_y = rd16(&hdr, 60);
                let band_h = rd16(&hdr, 62);

                let strings = read_v1_strings(&mut f, str_off, str_len)?;
                let raw_assets = read_at(&mut f, u64::from(asset_off), asset_count as usize * 32)?;
                let mut assets = Vec::with_capacity(asset_count as usize);
                let mut has_grayscale = false;
                for i in 0..asset_count as usize {
                    let row = &raw_assets[i * 32..(i + 1) * 32];
                    let sid = rd32(row, 0) as usize;
                    let fmt = row[9];
                    if fmt == 2 {
                        has_grayscale = true;
                    }
                    assets.push(V1Asset {
                        name: strings.get(sid).cloned().unwrap_or_default(),
                        w: rd16(row, 5),
                        h: rd16(row, 7),
                        format: fmt,
                        off: rd32(row, 10),
                        len: rd32(row, 14),
                        mask_off: rd32(row, 18),
                        mask_len: rd32(row, 22),
                    });
                }

                let meta = if meta_len > 0 && u64::from(meta_off) + u64::from(meta_len) <= file_size
                {
                    let mb = read_at(&mut f, u64::from(meta_off), meta_len as usize)?;
                    serde_json::from_slice::<V1Meta>(&mb).unwrap_or_default()
                } else {
                    V1Meta::default()
                };

                Ok(Self {
                    path: path.to_path_buf(),
                    file_size,
                    info: PackInfo::V1 {
                        screen_w,
                        screen_h,
                        band_y,
                        band_h,
                        insn_count: code_len / 7,
                        choice_count,
                        str_count: strings.len(),
                        has_grayscale,
                        assets,
                        meta,
                    },
                })
            }
            2 => {
                if hdr.len() < 72 {
                    return Err("v2 header shorter than 72 bytes".into());
                }
                let insn_count = rd32(&hdr, 8);
                let insn_off = rd32(&hdr, 12);
                let expr_count = rd32(&hdr, 16);
                let str_count = rd32(&hdr, 24);
                let str_off = rd32(&hdr, 28);
                let str_data_len = rd32(&hdr, 32);
                let str_data_off = rd32(&hdr, 36);
                let scene_count = rd32(&hdr, 40);
                let scene_off = rd32(&hdr, 44);
                let var_count = rd32(&hdr, 48);
                let img_hdr_off = rd32(&hdr, 68);

                let mut title = String::new();
                let mut author = String::new();
                if insn_count > 0 {
                    let first = read_at(&mut f, u64::from(insn_off), 16)?;
                    if first[0] == 31 {
                        // OP_META
                        let imm = rd32(&first, 8);
                        if let Ok(meta_str) =
                            read_v2_str(&mut f, str_count, str_off, str_data_len, str_data_off, imm)
                        {
                            if let Some((t, a)) = meta_str.split_once('\x1f') {
                                title = t.to_string();
                                author = a.to_string();
                            } else {
                                title = meta_str;
                            }
                        }
                    }
                }

                let mut scenes = Vec::with_capacity(scene_count as usize);
                let mut has_stats_scene = false;
                if scene_count > 0 {
                    let sraw = read_at(&mut f, u64::from(scene_off), scene_count as usize * 16)?;
                    for i in 0..scene_count as usize {
                        let b = &sraw[i * 16..(i + 1) * 16];
                        let name_id = rd32(b, 0);
                        let entry_pc = rd32(b, 4);
                        let label_count = rd16(b, 8);
                        let name = read_v2_str(
                            &mut f,
                            str_count,
                            str_off,
                            str_data_len,
                            str_data_off,
                            name_id,
                        )
                        .unwrap_or_default();
                        if name == "choicescript_stats" {
                            has_stats_scene = true;
                        }
                        scenes.push(V2SceneSummary {
                            name,
                            entry_pc,
                            label_count,
                        });
                    }
                }

                let mut images = Vec::new();
                if img_hdr_off >= 72 && u64::from(img_hdr_off) + 4 <= file_size {
                    let cnt_raw = read_at(&mut f, u64::from(img_hdr_off), 4)?;
                    let img_count = rd32(&cnt_raw, 0) as usize;
                    if u64::from(img_hdr_off) + 4 + (img_count as u64) * 20 <= file_size {
                        let tbl = read_at(&mut f, u64::from(img_hdr_off) + 4, img_count * 20)?;
                        for i in 0..img_count {
                            let b = &tbl[i * 20..(i + 1) * 20];
                            let name_id = rd32(b, 0);
                            let name = read_v2_str(
                                &mut f,
                                str_count,
                                str_off,
                                str_data_len,
                                str_data_off,
                                name_id,
                            )
                            .unwrap_or_else(|_| format!("image_{i}"));
                            images.push(V2ImageEntry {
                                name,
                                w: rd16(b, 4),
                                h: rd16(b, 6),
                                format: b[8],
                                align: b[9],
                                data_off: rd32(b, 12),
                                data_len: rd32(b, 16),
                            });
                        }
                    }
                }

                Ok(Self {
                    path: path.to_path_buf(),
                    file_size,
                    info: PackInfo::V2 {
                        title,
                        author,
                        insn_count,
                        expr_count,
                        str_count,
                        scene_count,
                        var_count,
                        has_stats_scene,
                        scenes,
                        images,
                    },
                })
            }
            other => Err(format!("Unsupported VNPK version {other}")),
        }
    }

    /// Decode a v1 frame into RGBA8 pixels for e-ink preview.
    pub fn decode_v1_frame_rgba(
        &self,
        asset_idx: usize,
        show_band: bool,
    ) -> Result<(usize, usize, Vec<u8>), String> {
        let (band_y, band_h, asset) = match &self.info {
            PackInfo::V1 {
                band_y,
                band_h,
                assets,
                ..
            } => {
                let a = assets
                    .get(asset_idx)
                    .ok_or_else(|| "v1 asset index out of range".to_string())?;
                (*band_y as usize, *band_h as usize, a)
            }
            PackInfo::V2 { .. } => return Err("Not a v1 pack".into()),
        };

        let w = asset.w as usize;
        let h = asset.h as usize;
        let rb = (w + 7) / 8;
        let plane_bytes = rb * h;

        let mut f = File::open(&self.path).map_err(|e| format!("open: {e}"))?;
        let raw = read_at(&mut f, u64::from(asset.off), asset.len as usize)?;
        let mut rgba = vec![248u8; w * h * 4];

        match asset.format {
            0 => {
                if raw.len() < plane_bytes {
                    return Err("Raw v1 asset truncated".into());
                }
                paint_1bit_into_rgba(&raw[..plane_bytes], w, h, &mut rgba);
            }
            1 => {
                let bw = unpackbits(&raw, plane_bytes)?;
                paint_1bit_into_rgba(&bw, w, h, &mut rgba);
            }
            2 => {
                let (bw, lsb, msb) = if asset.mask_off > 0
                    && asset.mask_len > asset.mask_off
                    && asset.mask_len < asset.len
                {
                    let p1 = asset.mask_off as usize;
                    let p2 = asset.mask_len as usize;
                    (
                        unpackbits(&raw[..p1], plane_bytes)?,
                        unpackbits(&raw[p1..p2], plane_bytes)?,
                        unpackbits(&raw[p2..], plane_bytes)?,
                    )
                } else {
                    let all = unpackbits(&raw, plane_bytes * 3)?;
                    (
                        all[..plane_bytes].to_vec(),
                        all[plane_bytes..plane_bytes * 2].to_vec(),
                        all[plane_bytes * 2..plane_bytes * 3].to_vec(),
                    )
                };
                for y in 0..h {
                    for x in 0..w {
                        let byte_idx = y * rb + (x >> 3);
                        let mask = 0x80u8 >> (x & 7);
                        let white = (bw[byte_idx] & mask) != 0;
                        let is_lsb = (lsb[byte_idx] & mask) != 0;
                        let is_msb = (msb[byte_idx] & mask) != 0;
                        // Warm paper-like e-ink tones
                        let tone: [u8; 3] = if white {
                            [246, 244, 238]
                        } else if is_lsb {
                            [96, 95, 92]
                        } else if is_msb {
                            [194, 192, 186]
                        } else {
                            [22, 22, 24]
                        };
                        let p = (y * w + x) * 4;
                        rgba[p] = tone[0];
                        rgba[p + 1] = tone[1];
                        rgba[p + 2] = tone[2];
                        rgba[p + 3] = 255;
                    }
                }
            }
            other => return Err(format!("Unknown v1 asset format {other}")),
        }

        if show_band && band_h > 0 && band_y < h {
            let y_end = (band_y + band_h).min(h);
            for y in band_y..y_end {
                for x in 0..w {
                    let p = (y * w + x) * 4;
                    if y < band_y + 2 {
                        rgba[p] = 46;
                        rgba[p + 1] = 90;
                        rgba[p + 2] = 136;
                    } else {
                        // Subtle translucent paper overlay showing where the dialogue box sits
                        rgba[p] = ((u16::from(rgba[p]) + 250 * 4) / 5) as u8;
                        rgba[p + 1] = ((u16::from(rgba[p + 1]) + 248 * 4) / 5) as u8;
                        rgba[p + 2] = ((u16::from(rgba[p + 2]) + 242 * 4) / 5) as u8;
                    }
                }
            }
        }

        Ok((w, h, rgba))
    }

    pub fn decode_v2_image_rgba(&self, img_idx: usize) -> Result<(usize, usize, Vec<u8>), String> {
        let entry = match &self.info {
            PackInfo::V2 { images, .. } => images
                .get(img_idx)
                .ok_or_else(|| "v2 image index out of range".to_string())?,
            PackInfo::V1 { .. } => return Err("Not a v2 pack".into()),
        };

        let w = entry.w as usize;
        let h = entry.h as usize;
        let rb = (w + 7) / 8;
        let plane_bytes = rb * h;
        let mut f = File::open(&self.path).map_err(|e| format!("open: {e}"))?;
        let raw = read_at(&mut f, u64::from(entry.data_off), entry.data_len as usize)?;
        let bits = match entry.format {
            0 => {
                if raw.len() < plane_bytes {
                    return Err("Raw v2 image truncated".into());
                }
                raw[..plane_bytes].to_vec()
            }
            1 => unpackbits(&raw, plane_bytes)?,
            other => return Err(format!("Unknown v2 image format {other}")),
        };
        let mut rgba = vec![248u8; w * h * 4];
        paint_1bit_into_rgba(&bits, w, h, &mut rgba);
        Ok((w, h, rgba))
    }
}

fn paint_1bit_into_rgba(bits: &[u8], w: usize, h: usize, rgba: &mut [u8]) {
    let rb = (w + 7) / 8;
    for y in 0..h {
        for x in 0..w {
            let white = (bits[y * rb + (x >> 3)] & (0x80u8 >> (x & 7))) != 0;
            let p = (y * w + x) * 4;
            if white {
                rgba[p] = 246;
                rgba[p + 1] = 244;
                rgba[p + 2] = 238;
            } else {
                rgba[p] = 22;
                rgba[p + 1] = 22;
                rgba[p + 2] = 24;
            }
            rgba[p + 3] = 255;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::BTreeSet;

    #[test]
    fn opens_question_v1_and_decodes_frame() {
        let p = Path::new("/home/yudi/dev/xteink-vn/question.vnpack");
        assert!(p.exists(), "question.vnpack missing");
        let pack = LoadedPack::open(p).expect("open question.vnpack");
        match &pack.info {
            PackInfo::V1 {
                screen_w,
                screen_h,
                assets,
                ..
            } => {
                assert_eq!((*screen_w, *screen_h), (800, 480));
                assert!(!assets.is_empty());
                let (w, h, rgba) = pack.decode_v1_frame_rgba(0, false).expect("decode frame 0");
                assert_eq!((w, h), (800, 480));
                assert_eq!(rgba.len(), 800 * 480 * 4);
            }
            _ => panic!("expected v1 pack"),
        }
    }

    #[test]
    fn decodes_grayscale_v1_if_present() {
        let p = Path::new("/tmp/sim-sd/gray-demo.vnpack");
        if !p.exists() {
            return;
        }
        let pack = LoadedPack::open(p).expect("open gray-demo.vnpack");
        let (_w, _h, rgba) = pack.decode_v1_frame_rgba(0, false).expect("decode gray frame");
        let distinct: BTreeSet<u8> = rgba.chunks_exact(4).map(|c| c[0]).collect();
        assert_eq!(distinct.len(), 4, "expected 4 distinct gray tones, got {:?}", distinct);
    }

    #[test]
    fn opens_v2_with_images_if_present() {
        let p = Path::new("/tmp/test_cs2_img.vnpack");
        if !p.exists() {
            return;
        }
        let pack = LoadedPack::open(p).expect("open test_cs2_img.vnpack");
        match &pack.info {
            PackInfo::V2 {
                title,
                images,
                ..
            } => {
                assert_eq!(title, "CS2 Image Test");
                assert_eq!(images.len(), 1);
                let (w, h, rgba) = pack.decode_v2_image_rgba(0).expect("decode v2 image");
                assert!(w > 0 && h > 0);
                assert_eq!(rgba.len(), w * h * 4);
            }
            _ => panic!("expected v2 pack"),
        }
    }

    #[test]
    fn opens_poma_v2_if_present() {
        let p = Path::new("/home/yudi/dev/cs-poma/poma.vnpack2");
        if !p.exists() {
            return;
        }
        let pack = LoadedPack::open(p).expect("open poma.vnpack2");
        match &pack.info {
            PackInfo::V2 {
                scene_count,
                has_stats_scene,
                images,
                ..
            } => {
                assert_eq!(*scene_count, 108);
                assert!(*has_stats_scene);
                assert!(images.is_empty());
            }
            _ => panic!("expected v2 pack"),
        }
    }
}
