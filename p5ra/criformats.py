"""Read-only parsers for the two CRI containers we need to inspect directly.

* HCA header: the header is never encrypted (only the audio frames are), so codec
  settings - bitrate, coded band counts, HFR, cipher type, volume, loop - can be read
  without a key. These band counts are the most direct evidence of a codec low-pass.
* AFS2 (.awb): a flat table of IDs and offsets. Also found embedded inside .acb files
  (memory-resident waveforms).

Layouts follow the public descriptions in vgmstream (src/coding/libs/clhca.c,
src/meta/awb.c); nothing here is reverse-engineered from the game.
"""
from __future__ import annotations

import math
import struct
from dataclasses import dataclass, field, asdict
from pathlib import Path

HCA_BANDS = 128          # MDCT coefficients per subframe; band k covers k*(sr/2)/128 Hz
HCA_FRAME_SAMPLES = 1024


def _chunk_name(raw: bytes) -> str:
    # chunk names may have the high bit set (header "masking") and are NUL-padded
    # ("fmt\0", "dec\0"); normalise to e.g. "fmt"
    return bytes(b & 0x7F for b in raw).decode("ascii", "replace").rstrip("\0 ")


@dataclass
class HcaHeader:
    version: str = ""
    header_size: int = 0
    channels: int = 0
    sample_rate: int = 0
    frame_count: int = 0
    encoder_delay: int = 0
    encoder_padding: int = 0
    frame_size: int = 0
    min_resolution: int = 0
    max_resolution: int = 0
    track_count: int = 1
    channel_config: int = 0
    total_band_count: int = 0
    base_band_count: int = 0
    stereo_band_count: int = 0
    bands_per_hfr_group: int = 0
    ms_stereo: int = 0
    vbr: bool = False
    ath_type: int | None = None
    cipher_type: int = 0
    volume: float = 1.0
    loop_start_frame: int | None = None
    loop_end_frame: int | None = None
    loop_start_delay: int = 0
    loop_end_padding: int = 0
    comment: str = ""
    chunks: list = field(default_factory=list)

    # ---- derived values -------------------------------------------------
    @property
    def num_samples(self) -> int:
        return self.frame_count * HCA_FRAME_SAMPLES - self.encoder_delay - self.encoder_padding

    @property
    def bitrate(self) -> int:
        return round(self.frame_size * 8 * self.sample_rate / HCA_FRAME_SAMPLES)

    def band_hz(self, bands: int) -> float:
        return bands * (self.sample_rate / 2) / HCA_BANDS

    @property
    def hfr_band_count(self) -> int:
        return max(0, self.total_band_count - self.base_band_count - self.stereo_band_count)

    @property
    def hfr_group_count(self) -> int:
        if self.bands_per_hfr_group <= 0:
            return 0
        return math.ceil(self.hfr_band_count / self.bands_per_hfr_group)

    @property
    def coded_bandwidth_hz(self) -> float:
        """Highest frequency carried by real (quantised) MDCT coefficients."""
        return self.band_hz(self.base_band_count + self.stereo_band_count)

    @property
    def discrete_stereo_bandwidth_hz(self) -> float:
        """Up to here both channels are coded independently. Between this and
        coded_bandwidth_hz the second channel is intensity-stereo (derived from the first)."""
        if self.channels >= 2 and self.stereo_band_count:
            return self.band_hz(self.base_band_count)
        return self.coded_bandwidth_hz

    @property
    def max_bandwidth_hz(self) -> float:
        """Highest frequency with any content at all (HFR reconstruction included)."""
        if self.hfr_group_count:
            return self.band_hz(self.total_band_count)
        return self.coded_bandwidth_hz

    @property
    def loop_start_sample(self) -> int | None:
        if self.loop_start_frame is None:
            return None
        return self.loop_start_frame * HCA_FRAME_SAMPLES + self.loop_start_delay - self.encoder_delay

    @property
    def loop_end_sample(self) -> int | None:
        if self.loop_end_frame is None:
            return None
        return (self.loop_end_frame + 1) * HCA_FRAME_SAMPLES - self.loop_end_padding - self.encoder_delay

    def summary(self) -> dict:
        d = asdict(self)
        d.pop("chunks")
        d.update(
            num_samples=self.num_samples,
            bitrate=self.bitrate,
            coded_bandwidth_hz=round(self.coded_bandwidth_hz),
            discrete_stereo_bandwidth_hz=round(self.discrete_stereo_bandwidth_hz),
            max_bandwidth_hz=round(self.max_bandwidth_hz),
            hfr_group_count=self.hfr_group_count,
            loop_start_sample=self.loop_start_sample,
            loop_end_sample=self.loop_end_sample,
            chunks=",".join(self.chunks),
        )
        return d


def parse_hca_header(buf: bytes) -> HcaHeader:
    if len(buf) < 8 or _chunk_name(buf[0:4]) != "HCA":
        raise ValueError("not an HCA stream")
    h = HcaHeader()
    ver, h.header_size = struct.unpack_from(">HH", buf, 4)
    h.version = f"{ver >> 8}.{ver & 0xFF}"
    pos, end = 8, min(h.header_size, len(buf))
    while pos + 4 <= end:
        name = _chunk_name(buf[pos:pos + 4])
        p = pos + 4
        if name == "fmt":
            h.channels = buf[p]
            h.sample_rate = int.from_bytes(buf[p + 1:p + 4], "big")
            h.frame_count, h.encoder_delay, h.encoder_padding = struct.unpack_from(">IHH", buf, p + 4)
            pos = p + 12
        elif name == "comp":
            (h.frame_size, h.min_resolution, h.max_resolution, h.track_count, h.channel_config,
             h.total_band_count, h.base_band_count, h.stereo_band_count, h.bands_per_hfr_group,
             h.ms_stereo) = struct.unpack_from(">HBBBBBBBBB", buf, p)
            pos = p + 12
        elif name == "dec":
            frame_size, mn, mx, total_m1, base_m1, tc_cc, stereo_type = struct.unpack_from(">HBBBBBB", buf, p)
            h.frame_size, h.min_resolution, h.max_resolution = frame_size, mn, mx
            h.total_band_count, h.base_band_count = total_m1 + 1, base_m1 + 1
            h.track_count, h.channel_config = tc_cc >> 4, tc_cc & 0xF
            h.stereo_band_count = (h.total_band_count - h.base_band_count) if stereo_type else 0
            pos = p + 8
        elif name == "vbr":
            h.vbr = True
            pos = p + 4
        elif name == "ath":
            h.ath_type = struct.unpack_from(">H", buf, p)[0]
            pos = p + 2
        elif name == "loop":
            h.loop_start_frame, h.loop_end_frame, h.loop_start_delay, h.loop_end_padding = \
                struct.unpack_from(">IIHH", buf, p)
            pos = p + 12
        elif name == "ciph":
            h.cipher_type = struct.unpack_from(">H", buf, p)[0]
            pos = p + 2
        elif name == "rva":
            h.volume = struct.unpack_from(">f", buf, p)[0]
            pos = p + 4
        elif name == "comm":
            n = buf[p]
            h.comment = buf[p + 1:p + 1 + n].split(b"\0")[0].decode("utf-8", "replace")
            pos = p + 1 + n
        elif name == "pad":
            break
        else:
            break  # unknown chunk or end of header (CRC follows)
        h.chunks.append(name)
    if h.track_count == 0:
        h.track_count = 1
    return h


@dataclass
class AwbEntry:
    index: int
    wave_id: int
    offset: int      # aligned start of the payload, absolute within the file/blob
    size: int


@dataclass
class Awb:
    version: int
    offset_size: int
    id_size: int
    alignment: int
    subkey: int
    entries: list
    header_size: int  # bytes up to and including the offset table (what ACBs mirror)


def parse_awb(buf: bytes, base: int = 0) -> Awb:
    b = buf[base:]
    if b[:4] != b"AFS2":
        raise ValueError("not an AFS2/AWB blob")
    version, offset_size, id_size = b[4], b[5], b[6]
    count, alignment, subkey = struct.unpack_from("<IHH", b, 8)
    id_fmt = {2: "<H", 4: "<I"}[id_size]
    off_fmt = {2: "<H", 4: "<I"}[offset_size]
    ids = [struct.unpack_from(id_fmt, b, 0x10 + i * id_size)[0] for i in range(count)]
    tbl = 0x10 + count * id_size
    offs = [struct.unpack_from(off_fmt, b, tbl + i * offset_size)[0] for i in range(count + 1)]
    entries = []
    for i in range(count):
        start = offs[i]
        if alignment > 1 and start % alignment:
            start += alignment - start % alignment
        entries.append(AwbEntry(i, ids[i], base + start, offs[i + 1] - start))
    return Awb(version, offset_size, id_size, alignment, subkey, entries, tbl + (count + 1) * offset_size)


@dataclass
class StreamInfo:
    container: str            # hca | awb | acb-embedded
    index: int                # position within the container (0-based)
    wave_id: int | None
    offset: int
    size: int
    codec: str                # hca | adx | unknown
    awb_subkey: int = 0
    hca: HcaHeader | None = None


def _codec_of(blob: bytes) -> str:
    if _chunk_name(blob[:4]) == "HCA":
        return "hca"
    if blob[:2] == b"\x80\x00":
        return "adx"
    return "unknown"


def streams_in_file(path: Path) -> list[StreamInfo]:
    """Every audio stream directly stored in a .hca, .awb, or .acb (embedded AWB) file."""
    data = Path(path).read_bytes()
    out: list[StreamInfo] = []

    def add_awb(base: int, container: str):
        awb = parse_awb(data, base)
        found = []
        for e in awb.entries:
            if e.offset + e.size > len(data):
                return  # header-only copy (a streaming ACB mirrors its .awb's offset table)
            blob = data[e.offset:e.offset + min(e.size, 4096)]
            codec = _codec_of(blob)
            hca = parse_hca_header(blob) if codec == "hca" else None
            found.append(StreamInfo(container, e.index, e.wave_id, e.offset, e.size, codec, awb.subkey, hca))
        if container == "awb" or any(s.codec != "unknown" for s in found):
            out.extend(found)

    if data[:4] == b"AFS2":
        add_awb(0, "awb")
    elif _chunk_name(data[:4]) == "HCA":
        out.append(StreamInfo("hca", 0, None, 0, len(data), "hca", 0, parse_hca_header(data[:4096])))
    elif data[:4] == b"@UTF":
        # ACB: memory-resident waveforms live in an AFS2 blob inside the @UTF table
        pos = data.find(b"AFS2")
        while pos >= 0:
            try:
                add_awb(pos, "acb-embedded")
            except (ValueError, struct.error, KeyError):
                pass
            pos = data.find(b"AFS2", pos + 4)
    return out


# ---------------------------------------------------------------- @UTF tables (ACB / ACF / CPK metadata)
_UTF_TYPES = {0: ">B", 1: ">b", 2: ">H", 3: ">h", 4: ">I", 5: ">i", 6: ">Q", 7: ">q", 8: ">f", 9: ">d"}


def parse_utf(buf: bytes, base: int = 0, nested: bool = True) -> tuple[str, list[dict]]:
    """Read a CRI @UTF table into (table_name, rows). Data cells holding another @UTF table are
    parsed recursively when nested=True (as {'@table': name, 'rows': [...]})."""
    if buf[base:base + 4] != b"@UTF":
        raise ValueError("not a @UTF table")
    b = base + 8
    (_ver, rows_off, str_off, data_off, name_off, ncol, row_w, nrow) = struct.unpack_from(">HHIIIHHI", buf, b)

    def cstr(off):
        s = b + str_off + off
        return buf[s:buf.index(b"\0", s)].decode("utf-8", "replace")

    def read(t, pos):
        if t in _UTF_TYPES:
            fmt = _UTF_TYPES[t]
            return struct.unpack_from(fmt, buf, pos)[0], struct.calcsize(fmt)
        if t == 0xA:
            return cstr(struct.unpack_from(">I", buf, pos)[0]), 4
        if t == 0xB:
            off, size = struct.unpack_from(">II", buf, pos)
            blob = buf[b + data_off + off:b + data_off + off + size]
            if nested and blob[:4] == b"@UTF":
                tn, r = parse_utf(blob)
                return {"@table": tn, "rows": r}, 8
            return blob, 8
        raise ValueError(f"unknown UTF type {t}")

    cols, pos = [], b + 0x18
    for _ in range(ncol):
        flags = buf[pos]
        name = cstr(struct.unpack_from(">I", buf, pos + 1)[0])
        pos += 5
        storage, t = flags & 0xF0, flags & 0x0F
        const = None
        if storage == 0x30:
            const, n = read(t, pos)
            pos += n
        cols.append((name, storage, t, const))
    rows = []
    for r in range(nrow):
        p = b + rows_off + r * row_w
        row = {}
        for name, storage, t, const in cols:
            if storage == 0x50:
                row[name], n = read(t, p)
                p += n
            else:
                row[name] = const
        rows.append(row)
    return cstr(name_off), rows
