# <batch_id>/instagram/posts.jsonl   ← platform=instagram records
import dataclasses
import json
import random
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Optional


@dataclass
class SocialPostItem:
	platform: str
	source: str
	post_id: str
	url: Optional[str]
	text: Optional[str]
	pub_date: Optional[datetime]
	scraped_at: datetime


def _parse_scraped_at(path: Path) -> datetime:
	m = re.search(r"(\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})", path.name)
	if m:
		return datetime.strptime(m.group(1), "%Y-%m-%d_%H-%M-%S").replace(tzinfo=timezone.utc)
	return datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)


def load_instagram_posts(path: str | Path) -> Iterator[SocialPostItem]:
	path = Path(path)
	scraped_at = _parse_scraped_at(path)
	with path.open(encoding="utf-8") as f:
		for line in f:
			line = line.strip()
			if not line:
				continue
			raw = json.loads(line)
			pub_date = None
			if raw.get("createdAt"):
				pub_date = datetime.fromisoformat(raw["createdAt"].replace("Z", "+00:00"))
			yield SocialPostItem(
				platform="instagram",
				source=raw.get("owner", {}).get("username") or "",
				post_id=raw["code"],
				url=raw.get("url"),
				text=raw.get("caption"),
				pub_date=pub_date,
				scraped_at=scraped_at,
			)


def sample_posts(src: str | Path, n: int, out: str | Path | None = None) -> Path:
	"""Pick n random SocialPostItems from src and write them to a new JSONL file."""
	src = Path(src)
	all_posts = list(load_instagram_posts(src))
	sampled = random.sample(all_posts, min(n, len(all_posts)))

	if out is None:
		out = src.parent / f"{src.stem}_sample{n}.jsonl"
	out = Path(out)

	with out.open("w", encoding="utf-8") as f:
		for post in sampled:
			record = dataclasses.asdict(post)
			record["pub_date"] = post.pub_date.isoformat() if post.pub_date else None
			record["scraped_at"] = post.scraped_at.isoformat()
			f.write(json.dumps(record, ensure_ascii=False) + "\n")

	return out


# HOW TO RUN
# ----------
# From the terminal, in the same folder as this file:
#
#   python3 randomizer_posts.py <source_file> <n>
#
# Examples:
#   python3 listings/randomizer_posts.py data/dataset_instagram-scraper_2025-09-26_11-58-13-759.jsonl 100
#   python3 listings/randomizer_posts.py data/dataset_instagram-scraper_2025-09-26_11-58-13-759.jsonl 500 --out my_sample.jsonl
#
# Arguments:
#   src    path to the source JSONL file (required)
#   n      number of random posts to pick (required)
#   --out  custom output file path (optional; defaults to <src>_sample<n>.jsonl)

if __name__ == "__main__":
	import argparse
	parser = argparse.ArgumentParser(description="Sample N random posts from an Instagram JSONL file.")
	parser.add_argument("src", help="Path to source JSONL file")
	parser.add_argument("n", type=int, help="Number of random posts to sample")
	parser.add_argument("--out", default=None, help="Output file path (optional)")
	args = parser.parse_args()
	result = sample_posts(args.src, args.n, args.out)
	print(f"Saved {args.n} posts → {result}")