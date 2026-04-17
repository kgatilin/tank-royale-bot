# Nexus - Robocode Tank Royale Bot

A competitive bot for [Robocode Tank Royale](https://robocode-dev.github.io/tank-royale/) implementing advanced 1v1 strategies.

## Strategy

**Movement: Wave Surfing**
- Detects enemy fire by monitoring energy drops
- Models incoming bullets as expanding waves from the enemy's position
- Simulates both orbital directions (CW/CCW) and picks the one with lower statistical danger
- Maintains perpendicular movement relative to the enemy with wall smoothing
- Learns danger profiles across rounds using guess-factor bins

**Targeting: Guess-Factor Gun**
- Tracks virtual bullets to build a statistical profile of enemy movement patterns
- Divides the maximum escape angle into 31 bins and records which bins the enemy occupies when waves arrive
- Aims at the highest-scoring bin once enough data is collected (10+ shots)
- Falls back to iterative circular/linear prediction when data is insufficient
- Adjusts firepower based on distance (3.0 close, 1.0 far) and conserves energy when low

**Radar: Tight 1v1 Lock**
- Narrow oscillation locked on the scanned enemy
- Independent gun/radar/body movement enabled

## Install

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Run

Start the Robocode Tank Royale server, then:

```bash
source .venv/bin/activate
python nexus/Nexus.py
```

Or specify a server URL:

```bash
python nexus/Nexus.py --server ws://localhost:7654
```

## Improving the bot

Key areas for iteration:

1. **Better wave surfing** - Add precise stop-position prediction, multiple wave handling, and flattener profiles
2. **Segmented guess-factors** - Segment GF stats by distance, enemy velocity, wall proximity, and acceleration
3. **Anti-pattern matching** - Randomize movement when enemy hit rate increases
4. **Melee support** - Add minimum-risk movement and multi-target radar sweep
5. **Dynamic firepower** - Factor in hit rate and energy advantage for firepower selection

## License

MIT
