#!/usr/bin/env python3
"""Validate config.yaml. Runs first in daily.yml and on PRs touching config.yaml."""
import argparse, sys

from config import ConfigError, load_config


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("path", nargs="?", default="config.yaml", help="path to config.yaml")
    a = p.parse_args()
    try:
        cfg = load_config(a.path)
    except ConfigError as e:
        sys.exit(f"{a.path}: invalid config — {e}")
    topics = ", ".join(t["id"] for t in cfg["topics"])
    print(f"ok: {a.path} ({len(cfg['topics'])} topics: {topics}; "
          f"newest_cap={cfg['settings']['newest_cap']}, best_cap={cfg['settings']['best_cap']}, "
          f"threshold={cfg['settings']['threshold']})")


if __name__ == "__main__":
    main()
