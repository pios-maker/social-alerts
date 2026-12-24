import asyncio
import json
import os
import subprocess
import time
import requests

# ==========================================
# SETTINGS
# ==========================================
TARGET_USER = "peach_fuzzz1"
MAX_DISCORD_FILE_MB = 9.5
BATCH_SIZE = 30  # Safe per-run cap to avoid Discord rate limits / timeouts

DISCORD_WEBHOOK_URL = os.getenv("DISCORD_WEBHOOK_IG")
IG_COOKIES_TXT = os.getenv("IG_COOKIES_TXT")  # Optional: Netscape-format cookies.txt content
COOKIE_FILE = "ig_cookies.txt"
MEMORY_FILE = f"archived_ig_{TARGET_USER}.txt"


def setup_cookies() -> list[str]:
    if IG_COOKIES_TXT and IG_COOKIES_TXT.strip():
        with open(COOKIE_FILE, "w", encoding="utf-8") as f:
            f.write(IG_COOKIES_TXT.strip() + "\n")
        return ["--cookies", COOKIE_FILE]
    return []


def load_archived() -> set:
    if not os.path.exists(MEMORY_FILE):
        return set()
    with open(MEMORY_FILE, "r", encoding="utf-8") as f:
        return set(line.strip() for line in f if line.strip())


def save_archived(item_id: str):
    with open(MEMORY_FILE, "a", encoding="utf-8") as f:
        f.write(f"{item_id}\n")


def get_all_ig_urls_ytdlp(user: str, cookie_args: list[str]) -> list[tuple[str, str]]:
    """Fetches all accessible Reel/video URLs and IDs from the Instagram profile."""
    items = []
    seen_ids = set()
    endpoints = [
        f"https://www.instagram.com/{user}/reels/",
        f"https://www.instagram.com/{user}/",
    ]
    for url in endpoints:
        try:
            cmd = [
                "yt-dlp",
                "--flat-playlist",
                "--print", "%(id)s|%(webpage_url)s",
                *cookie_args,
                url,
            ]
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            for line in res.stdout.splitlines():
                if "|" not in line:
                    continue
                vid, post_url = line.strip().split("|", 1)
                if vid and vid not in seen_ids:
                    seen_ids.add(vid)
                    items.append((vid, post_url))
            if items:
                break
        except Exception as e:
            print(f"   [INFO] yt-dlp fetch error on {url}: {e}")
    return items


def has_video_stream(file_path: str) -> bool:
    try:
        cmd = [
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=codec_name", "-of", "default=noprint_wrappers=1:nokey=1",
            file_path
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        return bool(res.stdout.strip())
    except Exception:
        return True


def compress_to_fit_discord(input_path: str, output_path: str) -> bool:
    try:
        cmd = [
            "ffmpeg", "-y", "-i", input_path,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "28",
            "-vf", "scale='min(720,iw)':-2",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "96k",
            "-movflags", "+faststart",
            output_path
        ]
        subprocess.run(cmd, capture_output=True, text=True, timeout=90, check=True)
        return os.path.exists(output_path) and os.path.getsize(output_path) > 10000
    except Exception as e:
        print(f"   [!] Compression failed: {e}")
        return False


def download_video(post_url: str, video_id: str, cookie_args: list[str]) -> str | None:
    raw_path = f"ig_raw_{video_id}.mp4"
    comp_path = f"ig_comp_{video_id}.mp4"

    for p in (raw_path, comp_path):
        if os.path.exists(p):
            os.remove(p)

    cmd = [
        "yt-dlp",
        "-f", "best[ext=mp4][vcodec^=avc]/best[ext=mp4]/best",
        "--merge-output-format", "mp4",
        "--no-playlist",
        *cookie_args,
        "-o", raw_path,
        post_url,
    ]
    try:
        subprocess.run(cmd, capture_output=True, text=True, timeout=90)
        if not os.path.exists(raw_path):
            return None

        if not has_video_stream(raw_path):
            os.remove(raw_path)
            return None

        size_mb = os.path.getsize(raw_path) / (1024 * 1024)
        if size_mb <= MAX_DISCORD_FILE_MB:
            return raw_path

        print(f"   [COMPRESS] Video is {size_mb:.2f} MB, compressing...")
        if compress_to_fit_discord(raw_path, comp_path):
            os.remove(raw_path)
            if os.path.getsize(comp_path) / (1024 * 1024) <= MAX_DISCORD_FILE_MB:
                return comp_path
            os.remove(comp_path)
    except Exception as e:
        print(f"   [!] Download error for {video_id}: {e}")
        for p in (raw_path, comp_path):
            if os.path.exists(p):
                os.remove(p)
    return None


def upload_to_discord(user: str, video_id: str, post_url: str, cookie_args: list[str]) -> bool:
    if not DISCORD_WEBHOOK_URL:
        print("❌ ERROR: DISCORD_WEBHOOK_IG secret is missing!")
        return False

    video_path = download_video(post_url, video_id, cookie_args)
    if not video_path:
        return False

    try:
        payload = {
            "username": "IG Archiver",
            "content": f"`@{user}` • ID `{video_id}`",
            "allowed_mentions": {"parse": []},
        }
        with open(video_path, "rb") as f:
            res = requests.post(
                DISCORD_WEBHOOK_URL,
                data={"payload_json": json.dumps(payload)},
                files={"file": (f"{user}_{video_id}.mp4", f, "video/mp4")},
                timeout=60,
            )
        os.remove(video_path)
        return res.status_code in (200, 204)
    except Exception as e:
        print(f"   [UPLOAD ERROR] {e}")
        if os.path.exists(video_path):
            os.remove(video_path)
        return False


def main():
    print(f"=== ARCHIVING INSTAGRAM @{TARGET_USER} ===")
    cookie_args = setup_cookies()
    if cookie_args:
        print("   Using IG_COOKIES_TXT authentication")
    else:
        print("   No IG_COOKIES_TXT provided (Instagram may block unauthenticated requests)")

    archived = load_archived()
    items = get_all_ig_urls_ytdlp(TARGET_USER, cookie_args)
    print(f"Total videos/reels discovered: {len(items)}")

    pending = [(vid, url) for vid, url in items if vid not in archived]
    print(f"Remaining to upload: {len(pending)}")

    batch = pending[:BATCH_SIZE]
    uploaded = 0

    for vid, post_url in batch:
        print(f"-> Processing {vid} ({post_url})...")
        if upload_to_discord(TARGET_USER, vid, post_url, cookie_args):
            save_archived(vid)
            archived.add(vid)
            uploaded += 1
            print(f"   ✅ Uploaded ({uploaded}/{len(batch)})")
            time.sleep(3)
        else:
            print(f"   ⚠️ Skipped/Failed {vid}")

    if os.path.exists(COOKIE_FILE):
        os.remove(COOKIE_FILE)

    print(f"=== BATCH COMPLETE: {uploaded} uploaded | {len(pending) - uploaded} remaining ===")


if __name__ == "__main__":
    main()
