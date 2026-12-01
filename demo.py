"""Deterministic fake Instagram data so the tool can be tried without any Meta setup."""
import hashlib
import random
from datetime import datetime, timedelta, timezone

from scoring import Post


def synthetic(handle: str) -> tuple[int, list[Post]]:
    r = random.Random(int(hashlib.sha256(handle.encode()).hexdigest()[:12], 16))
    followers = int(10 ** r.uniform(3.5, 5.6))
    view_rate = r.uniform(0.08, 0.9)
    now = datetime.now(timezone.utc)
    posts, age = [], 0.0
    for _ in range(24):
        age += r.uniform(1.0, 4.5)
        kind = "reel" if r.random() < 0.7 else r.choice(["post", "carousel"])
        views = int(followers * view_rate * r.lognormvariate(0, 0.6) * (1 if kind == "reel" else 0.5))
        reach = int(views * r.uniform(0.6, 0.9))
        posts.append(Post(kind, now - timedelta(days=age), views, reach,
                          likes=int(reach * r.uniform(0.02, 0.08)), comments=int(reach * r.uniform(0.001, 0.01)),
                          saves=int(reach * r.uniform(0.002, 0.02)), shares=int(reach * r.uniform(0.002, 0.02))))
    return followers, posts
