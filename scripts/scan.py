"""Step 1: inventory a photo folder (any folder, Google Takeout, Apple Photos export...).

  python scripts/scan.py "/path/to/photos"              # everything
  python scripts/scan.py "/path/to/photos" --limit 200  # try a sample first

Records size, sha256, dimensions, video length and (for Google Takeout) the .json sidecar
date/GPS for each file, and makes a 256px square preview in dashboard/data/thumbs/.
Read-only on your photos.
"""
import argparse, hashlib, json, os, random, re, shutil, subprocess, sys
from concurrent.futures import ThreadPoolExecutor

from PIL import Image, ImageOps
import imagehash

try:
    from pillow_heif import register_heif_opener
    register_heif_opener()
except ImportError:
    pass

sys.path.insert(0, os.path.dirname(__file__))
from common import DATA, IMG, THUMBS, VID, WORK, save
from photo_metadata import find_sidecar, gps_from_exif, takeout_gps
from scan_cache import ScanCache, fingerprint, cache_version

ap = argparse.ArgumentParser()
ap.add_argument("source")
ap.add_argument("--limit", type=int, default=0, help="only scan a random sample of N files")
ap.add_argument("--no-cache", action="store_true",
                help="perform a fresh scan without using cached results")
args = ap.parse_args()
src = os.path.abspath(os.path.expanduser(args.source))
if not os.path.isdir(src):
    sys.exit(f"Folder not found: {src}")

HAS_FFMPEG = shutil.which("ffmpeg") and shutil.which("ffprobe")
MINI = os.path.join(DATA, "mini")  # 72px copies for the animation, so hundreds can move smoothly
for d in (THUMBS, MINI):
    if os.path.isdir(d):
        shutil.rmtree(d)
    os.makedirs(d)


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def square(im, size=256):
    im = im.convert("RGB")
    s = min(im.size)
    left, top = (im.width - s) // 2, (im.height - s) // 2
    return im.crop((left, top, left + s, top + s)).resize((size, size))


def video_info(path, thumb):
    if not HAS_FFMPEG:
        return 0, 0, 0.0, None
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "stream=width,height:stream_tags=rotate,creation_time:format=duration:format_tags=creation_time", "-of", "json", path],
                       capture_output=True, text=True)
    j = json.loads(r.stdout or "{}")
    s = (j.get("streams") or [{}])[0]
    w, h = s.get("width", 0), s.get("height", 0)
    if str(s.get("tags", {}).get("rotate", "0")) in ("90", "-90", "270"):
        w, h = h, w
    dur = float(j.get("format", {}).get("duration", 0) or 0)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", "1" if dur > 2 else "0", "-i", path, "-frames:v", "1",
                    "-vf", "scale=256:256:force_original_aspect_ratio=increase,crop=256:256", thumb])
    created = (
        j.get("format", {}).get("tags", {}).get("creation_time")
        or s.get("tags", {}).get("creation_time")
    )
    return w, h, dur, created


def process_uncached(i, path, sc):
    ext = os.path.splitext(path)[1].lower()
    kind = "video" if ext in VID else "photo"
    rec = {"id": i, "path": path, "name": os.path.basename(path), "ext": ext, "kind": kind,
           "bytes": os.path.getsize(path), "sha256": sha(path)}
    thumb = os.path.join(THUMBS, f"{i}.jpg")
    try:
        if kind == "video":
            rec["w"], rec["h"], rec["duration"], created = video_info(path, thumb)
            if created:
                rec["capture_date"] = created
            if not os.path.exists(thumb):  # no ffmpeg: grey placeholder so the dashboard still works
                Image.new("RGB", (256, 256), (60, 60, 66)).save(thumb)
        else:
            with Image.open(path) as im:
                rec["w"], rec["h"] = im.size
                try:
                    exif = im.getexif()
                    coordinates = gps_from_exif(exif)

                    if coordinates:
                        rec["geo"] = coordinates
                        rec["geo_source"] = "exif"

                    details = exif.get_ifd(34665)
                    created = (
                        details.get(36867)
                        or exif.get(36867)
                        or details.get(36868)
                        or exif.get(36868)
                    )
                    if created:
                        rec["capture_date"] = str(created)
                except Exception:
                    pass
                im.draft("RGB", (512, 512))
                square(ImageOps.exif_transpose(im)).save(thumb, quality=80)
        with Image.open(thumb) as t:
            rec["phash"] = str(imagehash.phash(t))
            t.convert("RGB").resize((72, 72)).save(os.path.join(MINI, f"{i}.jpg"), quality=72)
    except Exception as e:  # unreadable file: keep it in the inventory, flag it
        rec["error"] = str(e)[:200]
        Image.new("RGB", (256, 256), (230, 228, 222)).save(thumb)
        Image.new("RGB", (72, 72), (230, 228, 222)).save(os.path.join(MINI, f"{i}.jpg"))
    if sc:
        try:
            with open(sc) as f:
                j = json.load(f)

            try:
                rec["taken"] = int(
                    j.get("photoTakenTime", {}).get("timestamp", 0)
                ) or None
            except (TypeError, ValueError):
                pass

            coordinates = takeout_gps(j)

            if coordinates and not rec.get("geo"):
                rec["geo"] = coordinates
                rec["geo_source"] = "takeout"
        except Exception:
            pass
    return rec


def process(args):
    i, path = args
    sc = find_sidecar(path)

    before = fingerprint(path, sc)

    thumb = os.path.join(THUMBS, f"{i}.jpg")
    mini = os.path.join(MINI, f"{i}.jpg")

    cached = cache.get(path, before) if cache else None

    if cached:
        record, thumbnail, small = cached

        record["id"] = i
        record["path"] = path

        with open(thumb, "wb") as f:
            f.write(thumbnail)

        with open(mini, "wb") as f:
            f.write(small)

    else:
        record = process_uncached(i, path, sc)

    after = fingerprint(path, find_sidecar(path))

    if before != after:
        raise RuntimeError(
            f"Source changed during scanning: {path}"
        )

    if cache and not cached and not record.get("error"):
        with open(thumb, "rb") as f:
            thumbnail = f.read()

        with open(mini, "rb") as f:
            small = f.read()

        cache.put(path, before, record, thumbnail, small)

    return record


from pathlib import Path
from path_policy import allowed_parts

files = []

for dp, dirs, names in os.walk(src, followlinks=False):
    dirs[:] = [
        d for d in dirs
        if allowed_parts(Path(dp, d).parts)
        and not os.path.islink(os.path.join(dp, d))
    ]

    for name in names:
        path = os.path.join(dp, name)

        if (
            not name.startswith(".")
            and os.path.splitext(name)[1].lower() in IMG | VID
            and not os.path.islink(path)
        ):
            files.append(path)

files.sort()

if not files:
    sys.exit("No photos or videos found in that folder.")
if args.limit and args.limit < len(files):
    files = sorted(random.Random(0).sample(files, args.limit))
print(f"Scanning {len(files)} files...", flush=True)
if not HAS_FFMPEG and any(os.path.splitext(f)[1].lower() in VID for f in files):
    print("  note: ffmpeg not installed, videos will get grey previews (Mac: brew install ffmpeg)")

try:
    workers = max(1, min(8, int(os.environ.get("PHOTO_SCAN_WORKERS", "2"))))
except ValueError:
    workers = 2

print(f"Scanner workers: {workers}", flush=True)

cache = None

if not args.no_cache and os.environ.get("PHOTO_SCAN_CACHE", "1") != "0":
    cache = ScanCache(
        Path(WORK) / "scan-cache.sqlite3",
        cache_version(HAS_FFMPEG),
    )

try:
    with ThreadPoolExecutor(workers) as ex:
        recs = []
        for n, r in enumerate(ex.map(process, enumerate(files)), 1):
            recs.append(r)
            if n == 1 or n % 5 == 0 or n == len(files):
                print(f"PROGRESS {n} {len(files)}", flush=True)
            if n % 200 == 0:
                print(f"  {n}/{len(files)}", flush=True)

finally:
    if cache:
        print(
            f"Cache: {cache.hits} hits, {cache.misses} misses",
            flush=True,
        )
        cache.close()

save(os.path.join(DATA, "inventory.json"), recs)
save(os.path.join(DATA, "source.json"), {"source": src, "limit": args.limit})
bad = [r["name"] for r in recs if "error" in r]
print(f"Done: {len(recs)} files ({sum(r['kind'] == 'video' for r in recs)} videos), "
      f"{sum(r['bytes'] for r in recs) / 1e9:.1f} GB" + (f", {len(bad)} unreadable: {bad[:5]}" if bad else ""))
