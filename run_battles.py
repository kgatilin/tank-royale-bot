#!/usr/bin/env python3
"""
Round-robin battle runner for Tank Royale Arena.

Runs all 1v1 matchups between provided bot directories using the Tank Royale
Runner JAR, then updates LEADERBOARD.md with results.

Usage:
    python run_battles.py bots/kgatilin/nexus bots/vmihalev/bot ...

Requires:
    - Java 17+ on PATH
    - robocode-tankroyale-runner.jar in current directory
    - Python robocode-tank-royale package installed (for bots)
"""

import json
import os
import re
import subprocess
import sys
from collections import defaultdict
from datetime import datetime, timezone
from itertools import combinations
from pathlib import Path


RUNNER_JAR = "robocode-tankroyale-runner.jar"
ROUNDS_PER_MATCH = 10
RESULTS_DIR = Path("battles/results")


def find_bot_name(bot_dir: str) -> str:
    """Extract bot name from the JSON metadata file."""
    bot_path = Path(bot_dir)
    for f in bot_path.glob("*.json"):
        with open(f) as fh:
            data = json.load(fh)
            return data.get("name", f.stem)
    return bot_path.name


def find_bot_author(bot_dir: str) -> str:
    """Extract author from directory structure (bots/<author>/<bot>/)."""
    parts = Path(bot_dir).parts
    # Expected: bots/<author>/<bot-name>
    for i, part in enumerate(parts):
        if part == "bots" and i + 1 < len(parts):
            return parts[i + 1]
    return "unknown"


def run_battle(bot1_dir: str, bot2_dir: str) -> dict | None:
    """
    Run a single 1v1 battle using the Runner JAR via a helper Kotlin script.
    Returns parsed results or None on failure.

    Since the Runner JAR is a library (not a CLI), we use a minimal Kotlin
    script inline via kotlinc -script, or fall back to a Java subprocess
    approach.
    """
    bot1_abs = str(Path(bot1_dir).resolve())
    bot2_abs = str(Path(bot2_dir).resolve())
    bot1_name = find_bot_name(bot1_dir)
    bot2_name = find_bot_name(bot2_dir)

    print(f"\n{'='*60}")
    print(f"Battle: {bot1_name} vs {bot2_name} ({ROUNDS_PER_MATCH} rounds)")
    print(f"{'='*60}")

    # Write a temporary Kotlin script that uses the runner API
    script = f"""
@file:Repository("https://repo1.maven.org/maven2/")
@file:DependsOn("dev.robocode.tankroyale:robocode-tankroyale-runner:0.40.2")

import dev.robocode.tankroyale.runner.BattleRunner
import dev.robocode.tankroyale.runner.BattleSetup
import dev.robocode.tankroyale.runner.BotEntry

BattleRunner.create {{ embeddedServer() }}.use {{ runner ->
    val bots = listOf(
        BotEntry.of("{bot1_abs}"),
        BotEntry.of("{bot2_abs}")
    )
    val setup = BattleSetup.classic {{ numberOfRounds = {ROUNDS_PER_MATCH} }}
    val results = runner.runBattle(setup, bots)
    results.results.forEach {{ r ->
        println("RESULT|${{r.name}}|${{r.totalScore}}|${{r.survival}}|${{r.lastSurvivorBonus}}|${{r.bulletDamage}}|${{r.ramDamage}}")
    }}
}}
"""
    script_path = Path("_battle_tmp.main.kts")
    script_path.write_text(script)

    try:
        result = subprocess.run(
            ["kotlin", str(script_path)],
            capture_output=True, text=True, timeout=300,
            env={**os.environ, "JAVA_OPTS": "-Xmx512m"}
        )

        if result.returncode != 0:
            print(f"  Battle failed (exit {result.returncode})")
            if result.stderr:
                print(f"  stderr: {result.stderr[:500]}")
            return None

        # Parse RESULT lines
        results = []
        for line in result.stdout.splitlines():
            if line.startswith("RESULT|"):
                parts = line.split("|")
                if len(parts) >= 7:
                    results.append({
                        "name": parts[1],
                        "totalScore": float(parts[2]),
                        "survival": float(parts[3]),
                        "lastSurvivorBonus": float(parts[4]),
                        "bulletDamage": float(parts[5]),
                        "ramDamage": float(parts[6]),
                    })

        if len(results) >= 2:
            # Sort by score descending
            results.sort(key=lambda r: r["totalScore"], reverse=True)
            winner = results[0]["name"]
            print(f"  Winner: {winner}")
            for r in results:
                print(f"    {r['name']}: score={r['totalScore']:.0f}")
            return {"bot1": bot1_name, "bot2": bot2_name, "results": results, "winner": winner}
        else:
            print("  Could not parse battle results")
            return None

    except subprocess.TimeoutExpired:
        print("  Battle timed out (5 min)")
        return None
    except FileNotFoundError:
        print("  'kotlin' not found on PATH. Install Kotlin or use kotlinc.")
        return None
    finally:
        script_path.unlink(missing_ok=True)


def update_leaderboard(bot_dirs: list[str], battle_results: list[dict]):
    """Generate LEADERBOARD.md from battle results."""
    stats = {}

    # Initialize all bots
    for bot_dir in bot_dirs:
        name = find_bot_name(bot_dir)
        author = find_bot_author(bot_dir)
        stats[name] = {
            "author": author,
            "wins": 0,
            "losses": 0,
            "total_score": 0.0,
        }

    # Tally results
    for battle in battle_results:
        winner_name = battle["winner"]
        for r in battle["results"]:
            if r["name"] in stats:
                stats[r["name"]]["total_score"] += r["totalScore"]
                if r["name"] == winner_name:
                    stats[r["name"]]["wins"] += 1
                else:
                    stats[r["name"]]["losses"] += 1

    # Sort by wins desc, then total score desc
    ranked = sorted(
        stats.items(),
        key=lambda x: (x[1]["wins"], x[1]["total_score"]),
        reverse=True,
    )

    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    lines = [
        "# Leaderboard",
        "",
        "| Rank | Bot | Author | Wins | Losses | Win Rate | Last Updated |",
        "|------|-----|--------|------|--------|----------|--------------|",
    ]

    for i, (name, s) in enumerate(ranked, 1):
        total = s["wins"] + s["losses"]
        rate = f"{s['wins']/total*100:.0f}%" if total > 0 else "-"
        lines.append(
            f"| {i} | {name} | {s['author']} | {s['wins']} | {s['losses']} | {rate} | {now} |"
        )

    lines.append("")
    lines.append("*Updated automatically by CI after each push.*")
    lines.append("")

    Path("LEADERBOARD.md").write_text("\n".join(lines))
    print(f"\nLeaderboard updated: {len(ranked)} bot(s)")


def main():
    bot_dirs = sys.argv[1:]
    if len(bot_dirs) < 2:
        print("Need at least 2 bot directories for battles.")
        print("Usage: python run_battles.py bots/player1/bot1 bots/player2/bot2 ...")
        sys.exit(1)

    print(f"Bots: {', '.join(find_bot_name(d) for d in bot_dirs)}")
    print(f"Matchups: {len(list(combinations(bot_dirs, 2)))}")

    # Run round-robin
    all_results = []
    for bot1, bot2 in combinations(bot_dirs, 2):
        result = run_battle(bot1, bot2)
        if result:
            all_results.append(result)

    # Save raw results
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    results_file = RESULTS_DIR / "latest.json"
    results_file.write_text(json.dumps(all_results, indent=2))
    print(f"\nRaw results: {results_file}")

    # Update leaderboard
    update_leaderboard(bot_dirs, all_results)


if __name__ == "__main__":
    main()
