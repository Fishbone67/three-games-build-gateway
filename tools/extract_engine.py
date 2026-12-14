#!/usr/bin/env python3
"""
extract_engine.py — Stream-selectively extract a UE5 engine zip that is split
into fixed-size chunk assets on a GitHub Release, WITHOUT ever storing the full
archive on disk.

Why: the runner disk (72G) cannot hold both the 42G zip and the ~25G of
compile-essential files. We parse the zip64 central directory (fetched via HTTP
Range from the last chunk), select only entries needed for headless C++
compilation, then fetch each entry's bytes via Range requests in offset order.

Modes:
  default            — fetch chunks from GitHub Release via Range requests
  --source-dir DIR   — read chunk files from a local directory (testing)

Usage (CI):
  GH_TOKEN=... python3 tools/extract_engine.py --dest "$HOME/UE5"
"""
import argparse, collections, fnmatch, os, struct, sys, time, urllib.request, zlib

REPO = os.environ.get("ENGINE_REPO", "Fishbone67/shiguang-home")
RELEASE = os.environ.get("ENGINE_RELEASE", "engine-relay")
CHUNK_PREFIX = os.environ.get("ENGINE_CHUNK_PREFIX", "chunk_")
BLOCK = 4 * 1024 * 1024
PREFETCH = 2

# ---- include rules (lean compile-essential set, ~25G unc) -------------------
EXCLUDE_PLUGIN_CATS = {"MetaHuman", "Experimental", "VirtualProduction", "Enterprise",
                       "Developer", "Tests", "Media", "TextureGraph", "Training",
                       "Examples", "FirstParty"}
EXCLUDE_PLUGINS = {"ChaosClothAsset", "ChaosCloth", "ChaosFleet", "ChaosMover",
    "ChaosModularVehicle", "GeometryFlow", "DatasmithImporter", "Avalanche", "USDCore",
    "GeoReferencing", "Harmonix", "MeshModelingToolset", "Concert", "PixelStreaming2",
    "NNERuntimeRDG", "NNERuntimeIREE", "ProceduralVegetationEditor", "TextToSpeech",
    "UAF", "Web", "AIAssistant", "Doodle", "ControlRigPhysics", "AnimationSharing",
    "AudioSynesthesia", "InterchangeTests"}

def included(name):
    if name.startswith("Engine/Plugins/"):
        seg = name.split("/")
        if name.endswith(".uplugin"):
            return True  # plugin descriptors — always, any depth
        # plugin Sdks dirs carry vendored libs (Oodle etc.) needed at link time
        if "Sdks/" in name:
            return not name.endswith(".o")
        # variable-depth plugin trees: locate the marker segment
        # Shaders: plugin modules call AddShaderSourceDirectoryMapping at
        # startup, which checkf-asserts the mapped directory exists
        # (ShaderCore.cpp bDirectoryExists) — e.g. GLTFExporter/Shaders.
        # Content: loaded-plugin module startup and CDOs reference plugin
        # assets (MeshModelingToolset /MeshModelingToolset/Materials/
        # M_DynamicMeshComponentVtxColor ensure at PostEngineInit); assets
        # are loaded on demand so shipping them costs disk only.
        for i, s in enumerate(seg):
            if s in ("Source", "Config", "Intermediate", "Shaders", "Content"):
                return not name.endswith(".o")
            if s == "Binaries":
                nxt = seg[i+1] if i + 1 < len(seg) else ""
                if nxt == "Linux":
                    # All plugin Linux binaries ship. The editor's enabled-plugin
                    # set is not statically known: EnabledByDefault plugins
                    # (PlatformCrypto loads at EarliestPossible), engine-config
                    # enabled plugins (PythonScriptPlugin) and project plugin
                    # dependency chains (Niagara -> MeshModelingToolset) all
                    # attempt module loads at startup. A missing module either
                    # fails the commandlet with "Exiting abnormally" or, for
                    # EarliestPossible phases, crashed with an assertion in
                    # QueuedThreadPoolWrapper.cpp (ReleaseWorkNoLock). Keeping
                    # every plugin's Linux binaries (~4.6 GiB unc) ends this
                    # class of startup failures; Source/Config stay filtered as
                    # before.
                    return True
                return False
        return len(seg) == 5  # other plugin root files (licenses, tiny); deep
                              # paths without a marker are content — exclude
    if name.startswith(("Engine/Build/", "Engine/Config/", "Engine/Source/",
                        "Engine/Shaders/")):
        return True
    if name.startswith("Engine/Extras/ThirdPartyNotUE/SDKs/HostLinux/"):
        return True  # bundled v26 clang toolchain required by UBT SDK validation
    # Engine/Platforms excluded: Android/iOS extension descriptors reference
    # parent plugins across excluded categories; irrelevant for Linux builds.
    if name.startswith("Engine/Programs/UnrealHeaderTool/"):
        return True  # UHT config (DelegateParameterCountStrings etc.) — without
                     # it UHT rejects *_OneParam/*_TwoParams delegate macros
    if name.startswith("Engine/Intermediate/"):
        return not name.endswith(".o")          # skip 6.25G of precompiled objects
    if name.startswith("Engine/Binaries/Linux/"):
        return True
    if name.startswith("Engine/Binaries/DotNET/"):
        rest = name[len("Engine/Binaries/DotNET/"):]
        if "/" not in rest:
            return True  # root helper DLLs (AgentInterface etc.) — UBT runtime deps
        if rest.startswith("EpicGames.Perforce.Native/linux-x64/"):
            return True  # native dep of UBT's Perforce support on Linux
        return rest.split("/")[0] in ("UnrealBuildTool", "OidcToken")
    if name.startswith("Engine/Binaries/ThirdParty/"):
        rest = name[len("Engine/Binaries/ThirdParty/"):]
        if rest.split("/")[0] == "CEF3":
            return False
        low = rest.lower()
        return "/linux" in low or "/unix/" in low or low.startswith("dotnet/") or "/dotnet" in low
    # Engine content (~350M without Localization): CDO constructors of core
    # editor widgets reference /Engine/EngineFonts/Roboto, /Engine/EngineMaterials/
    # Widget3DPassThrough_* etc.; each missing asset logs LogUObjectGlobals Error
    # and the commandlet exits with "Exiting abnormally". Localization (~2.5G)
    # is deferred — missing loc data degrades gracefully, ICU data lives under
    # Engine/Content/Internationalization (the editor segfaults without it).
    if name.startswith("Engine/Content/") and not name.startswith("Engine/Content/Localization/"):
        return True
    return False

# ---- ranged chunk reader ----------------------------------------------------
class ChunkReader:
    def __init__(self, assets, token, source_dir=None):
        # assets: list of (name, size) in chunk order
        self.assets = assets
        self.offsets = []
        acc = 0
        for _, size in assets:
            self.offsets.append(acc)
            acc += size
        self.total = acc
        self.token = token
        self.source_dir = source_dir
        self.signed = {}
        self.cache = collections.OrderedDict()  # (asset_idx, blk) -> bytes
        self.fetched = 0
        self.requests = 0

    def _prime(self, idx):
        """Get a signed download URL for one asset via a 1-byte probe."""
        if idx in self.signed:
            return self.signed[idx]
        if self.source_dir:
            self.signed[idx] = os.path.join(self.source_dir, self.assets[idx][0])
            return self.signed[idx]
        url = f"https://api.github.com/repos/{REPO}/releases/assets/{self._asset_ids[idx]}"
        req = urllib.request.Request(url, headers={
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/octet-stream",
            "User-Agent": "engine-extractor",
            "Range": "bytes=0-0",
        })
        for attempt in range(4):
            try:
                resp = urllib.request.urlopen(req, timeout=60)
                final = resp.geturl()
                resp.read(1)
                resp.close()
                self.signed[idx] = final
                return final
            except urllib.error.HTTPError as e:
                if e.code in (403, 429) and attempt < 3:
                    time.sleep(5 * (attempt + 1))
                    continue
                raise
        raise RuntimeError(f"cannot prime asset idx {idx}")

    def set_asset_ids(self, ids):
        self._asset_ids = ids

    def _fetch_range(self, idx, start, length):
        url = self._prime(idx)
        if self.source_dir:
            with open(url, "rb") as f:
                f.seek(start)
                return f.read(length)
        req = urllib.request.Request(url, headers={
            "User-Agent": "engine-extractor",
            "Range": f"bytes={start}-{start+length-1}",
        })
        for attempt in range(4):
            try:
                resp = urllib.request.urlopen(req, timeout=120)
                data = resp.read()
                resp.close()
                self.requests += 1
                self.fetched += len(data)
                return data
            except Exception as e:
                if attempt == 3:
                    raise
                # signed URL may have expired — re-prime once
                self.signed.pop(idx, None)
                self._prime(idx)
                time.sleep(3 * (attempt + 1))
        raise RuntimeError("unreachable")

    def read(self, offset, length):
        out = bytearray()
        end = offset + length
        while offset < end:
            # locate asset
            idx = self._asset_for(offset)
            astart = self.offsets[idx]
            aend = astart + self.assets[idx][1]
            n = min(end - offset, aend - offset)
            local = offset - astart
            remaining = n
            pos = local
            while remaining > 0:
                blk = pos // BLOCK
                boff = pos % BLOCK
                take = min(remaining, BLOCK - boff, self.assets[idx][1] - pos)
                key = (idx, blk)
                if key not in self.cache:
                    bstart = blk * BLOCK
                    blen = min(BLOCK, self.assets[idx][1] - bstart)
                    self.cache[key] = self._fetch_range(idx, bstart, blen)
                    self.cache.move_to_end(key)
                    while len(self.cache) > 8:
                        self.cache.popitem(last=False)
                chunk = self.cache[key]
                out += chunk[boff:boff+take]
                pos += take
                remaining -= take
                if pos >= self.assets[idx][1]:
                    break
            offset += n
        return bytes(out)

    def _asset_for(self, offset):
        lo, hi = 0, len(self.offsets) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self.offsets[mid] <= offset:
                lo = mid
            else:
                hi = mid - 1
        return lo

# ---- zip64 central directory ------------------------------------------------
def parse_central_directory(reader):
    tail_len = min(1024*1024, reader.total)
    tail = reader.read(reader.total - tail_len, tail_len)
    z64loc = tail.rfind(b"PK\x06\x07")
    if z64loc != -1:
        z64_ofs = struct.unpack("<Q", tail[z64loc+8:z64loc+16])[0]
        local = z64_ofs - (reader.total - len(tail))
        s = struct.unpack("<IQHHIIQQQQ", tail[local:local+56])
        n_total, cd_size, cd_ofs = s[7], s[8], s[9]
    else:
        eocd = tail.rfind(b"PK\x05\x06")
        assert eocd != -1, "no EOCD found"
        sig, disk, cddisk, n_disk, n_total, cd_size, cd_ofs, clen = struct.unpack(
            "<IHHHHIIH", tail[eocd:eocd+22])
        if cd_ofs == 0xFFFFFFFF or n_total == 0xFFFF:
            raise RuntimeError("zip64 fields required but locator missing")
    print(f"entries={n_total} cd_size={cd_size} cd_ofs={cd_ofs}", flush=True)
    cd = reader.read(cd_ofs, cd_size)
    records = []
    p = 0
    while p + 46 <= len(cd) and cd[p:p+4] == b"PK\x01\x02":
        (ver, verneed, flags, method, mtime, mdate, crc, csize, usize,
         nlen, elen, clen2, diskno, iattr, eattr, ofs) = struct.unpack("<HHHHHHIIIHHHHHII", cd[p+4:p+46])
        name = cd[p+46:p+46+nlen].decode("utf-8", "replace")
        extra = cd[p+46+nlen:p+46+nlen+elen]
        q = 0
        while q + 4 <= len(extra):
            hid, hsz = struct.unpack("<HH", extra[q:q+4])
            if hid == 1:
                r = q + 4
                if usize == 0xFFFFFFFF: usize = struct.unpack("<Q", extra[r:r+8])[0]; r += 8
                if csize == 0xFFFFFFFF: csize = struct.unpack("<Q", extra[r:r+8])[0]; r += 8
                if ofs == 0xFFFFFFFF: ofs = struct.unpack("<Q", extra[r:r+8])[0]; r += 8
            q += 4 + hsz
        records.append((name, csize, usize, ofs, method, eattr))
        p += 46 + nlen + elen + clen2
    print(f"parsed {len(records)} central directory records", flush=True)
    return records

# ---- extraction --------------------------------------------------------------
def extract(records, reader, dest):
    selected = [r for r in records if included(r[0]) and not r[0].endswith("/")]
    selected.sort(key=lambda r: r[3])  # local header offset order
    total_unc = sum(r[2] for r in selected)
    print(f"selected {len(selected)} files, {total_unc/2**30:.2f} GiB uncompressed", flush=True)

    done = 0
    bytes_out = 0
    t0 = time.time()
    for name, csize, usize, ofs, method, eattr in selected:
        # local header
        hdr = reader.read(ofs, 30)
        assert hdr[:4] == b"PK\x03\x04", f"bad local header at {ofs} for {name}"
        nlen, elen = struct.unpack("<HH", hdr[26:30])
        data_ofs = ofs + 30 + nlen + elen
        raw = reader.read(data_ofs, csize)
        if method == 8:
            data = zlib.decompressobj(-15).decompress(raw)
        elif method == 0:
            data = raw
        else:
            print(f"  !! unsupported method {method} for {name}", flush=True)
            continue
        if len(data) != usize:
            print(f"  !! size mismatch {name}: {len(data)} != {usize}", flush=True)

        rel = name
        target = os.path.join(dest, rel)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        mode = (eattr >> 16) & 0xFFFF
        if mode and (mode & 0o170000) == 0o120000:  # symlink
            link = data.decode("utf-8", "replace")
            if os.path.lexists(target):
                os.unlink(target)
            os.symlink(link, target)
        else:
            with open(target, "wb") as f:
                f.write(data)
            if mode:
                perm = mode & 0o7777
                if perm: os.chmod(target, perm)
        done += 1
        bytes_out += len(data)
        if done % 2000 == 0:
            rate = bytes_out / max(time.time() - t0, 1) / 2**20
            print(f"  {done}/{len(selected)} files, {bytes_out/2**30:.2f} GiB, {rate:.0f} MiB/s", flush=True)
    print(f"DONE {done} files, {bytes_out/2**30:.2f} GiB in {time.time()-t0:.0f}s "
          f"(fetched {reader.fetched/2**30:.2f} GiB in {reader.requests} requests)", flush=True)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dest", default=os.path.expanduser("~/UE5"))
    ap.add_argument("--token", default=os.environ.get("GH_TOKEN", ""))
    ap.add_argument("--source-dir", default=None, help="local dir with chunk files (testing)")
    ap.add_argument("--limit", type=int, default=0, help="extract at most N files (testing)")
    args = ap.parse_args()

    if args.source_dir:
        files = sorted(f for f in os.listdir(args.source_dir) if f.startswith("chunk_"))
        assets = [(f, os.path.getsize(os.path.join(args.source_dir, f))) for f in files]
        reader = ChunkReader(assets, "", source_dir=args.source_dir)
        reader.set_asset_ids(list(range(len(assets))))
    else:
        import json
        req = urllib.request.Request(
            f"https://api.github.com/repos/{REPO}/releases/tags/{RELEASE}",
            headers={"Authorization": f"Bearer {args.token}", "User-Agent": "engine-extractor"})
        info = json.load(urllib.request.urlopen(req, timeout=60))
        assets = sorted(((a["name"], a["size"], a["id"]) for a in info["assets"] if a["name"].startswith(CHUNK_PREFIX)))
        reader = ChunkReader([(n, s) for n, s, _ in assets], args.token)
        reader.set_asset_ids([i for _, _, i in assets])
    print(f"{len(reader.assets)} chunks, total {reader.total/2**30:.2f} GiB", flush=True)

    records = parse_central_directory(reader)
    if args.limit:
        kept = [r for r in records if included(r[0])][:args.limit]
        records = kept
    extract(records, reader, args.dest)

if __name__ == "__main__":
    main()
