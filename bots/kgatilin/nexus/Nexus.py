"""
Nexus - Competitive Robocode Tank Royale bot.

Implements:
  - Wave surfing for movement (dodge enemy bullets)
  - Guess-factor targeting with linear/circular prediction fallback
  - Tight 1v1 radar lock
"""

import math
import sys
import os
from collections import deque
from dataclasses import dataclass, field
from typing import Optional

from robocode_tank_royale.bot_api import Bot, BotInfo, Color

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
BOT_RADIUS = 18
MAX_SPEED = 8.0
ACCELERATION = 1.0
DECELERATION = 2.0
MAX_FIREPOWER = 3.0
MIN_FIREPOWER = 0.1
WALL_MARGIN = 40  # stay this far from walls
GF_BINS = 31  # guess-factor bins (odd so 0 is center)
GF_ZERO = GF_BINS // 2  # index of GF=0
HISTORY_LEN = 200  # ticks of enemy data to keep


def bullet_speed(power: float) -> float:
    return 20.0 - 3.0 * power


def bullet_damage(power: float) -> float:
    dmg = 4.0 * power
    if power > 1.0:
        dmg += 2.0 * (power - 1.0)
    return dmg


def max_escape_angle(bullet_vel: float) -> float:
    """Maximum escape angle in radians for a given bullet speed."""
    if bullet_vel <= 0:
        return math.pi
    return math.asin(min(1.0, MAX_SPEED / bullet_vel))


def clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


def normalize_abs(angle_deg: float) -> float:
    """Normalize angle to [0, 360)."""
    angle_deg %= 360.0
    if angle_deg < 0:
        angle_deg += 360.0
    return angle_deg


def normalize_rel(angle_deg: float) -> float:
    """Normalize angle to [-180, 180)."""
    angle_deg %= 360.0
    if angle_deg >= 180.0:
        angle_deg -= 360.0
    elif angle_deg < -180.0:
        angle_deg += 360.0
    return angle_deg


def angle_between(x1: float, y1: float, x2: float, y2: float) -> float:
    """Absolute angle in degrees from (x1,y1) to (x2,y2). 0=east, CCW positive."""
    return normalize_abs(math.degrees(math.atan2(y2 - y1, x2 - x1)))


def project(x: float, y: float, angle_deg: float, dist: float):
    """Project point by distance along angle (degrees)."""
    rad = math.radians(angle_deg)
    return x + dist * math.cos(rad), y + dist * math.sin(rad)


# ---------------------------------------------------------------------------
# EnemyState — tracks the opponent's history
# ---------------------------------------------------------------------------
@dataclass
class EnemySnapshot:
    tick: int
    x: float
    y: float
    energy: float
    direction: float  # heading in degrees
    speed: float


class EnemyState:
    """Accumulates scanned-bot data and exposes derived quantities."""

    def __init__(self):
        self.history: deque[EnemySnapshot] = deque(maxlen=HISTORY_LEN)
        self.last: Optional[EnemySnapshot] = None
        self.prev: Optional[EnemySnapshot] = None

    def reset(self):
        self.history.clear()
        self.last = None
        self.prev = None

    def update(self, x: float, y: float, energy: float,
               direction: float, speed: float, tick: int):
        snap = EnemySnapshot(tick, x, y, energy, direction, speed)
        self.prev = self.last
        self.last = snap
        self.history.append(snap)

    @property
    def alive(self) -> bool:
        return self.last is not None

    @property
    def turn_rate_deg(self) -> float:
        """Approximate turn rate from last two observations."""
        if self.prev is None or self.last is None:
            return 0.0
        dt = self.last.tick - self.prev.tick
        if dt == 0:
            return 0.0
        delta = normalize_rel(self.last.direction - self.prev.direction)
        return delta / dt

    def energy_drop(self) -> Optional[float]:
        """Return energy drop if enemy just fired (between prev and last scan)."""
        if self.prev is None or self.last is None:
            return None
        drop = self.prev.energy - self.last.energy
        # A fire costs between MIN_FIREPOWER and MAX_FIREPOWER energy.
        # Getting hit by *our* bullet gives them +3*fp energy, so drop can be negative.
        # Collisions cost 0.6 energy. We only treat 0.1 <= drop <= 3.0 as a shot.
        if MIN_FIREPOWER - 0.01 <= drop <= MAX_FIREPOWER + 0.01:
            return clamp(drop, MIN_FIREPOWER, MAX_FIREPOWER)
        return None


# ---------------------------------------------------------------------------
# Wave — an expanding circle from the enemy's gun position
# ---------------------------------------------------------------------------
@dataclass
class Wave:
    origin_x: float
    origin_y: float
    fire_tick: int
    bullet_vel: float
    direction_to_me: float  # absolute angle from enemy to my pos at fire time
    power: float
    hit_gf: Optional[float] = None  # set after wave passes

    def radius(self, current_tick: int) -> float:
        return self.bullet_vel * (current_tick - self.fire_tick)

    def has_passed(self, my_x: float, my_y: float, current_tick: int) -> bool:
        dist = math.hypot(my_x - self.origin_x, my_y - self.origin_y)
        return self.radius(current_tick) > dist + BOT_RADIUS


# ---------------------------------------------------------------------------
# WaveSurfer — movement system
# ---------------------------------------------------------------------------
class WaveSurfer:
    """Simplified wave surfing for 1v1.

    Core idea:
      1. Detect enemy fire via energy drops.
      2. Create a Wave (expanding circle from enemy position).
      3. Each tick, evaluate danger for clockwise vs counter-clockwise orbital
         movement and pick the safer option.
      4. Between waves, use perpendicular movement with random-ish direction
         flipping to stay unpredictable.
    """

    def __init__(self):
        self.waves: list[Wave] = []
        # Accumulated danger stats per GF bin (persists across rounds for learning)
        self.surf_stats: list[float] = [0.0] * GF_BINS
        self.direction: int = 1  # +1 = CCW orbital, -1 = CW orbital
        self.last_enemy_energy: Optional[float] = None

    def reset_round(self):
        """Called at the start of each round."""
        self.waves.clear()
        self.last_enemy_energy = None
        # surf_stats intentionally NOT cleared — learn across rounds

    def check_enemy_fire(self, enemy: EnemyState, my_x: float, my_y: float, tick: int):
        """Detect enemy fire and create a new wave."""
        drop = enemy.energy_drop()
        if drop is not None and enemy.prev is not None:
            power = drop
            vel = bullet_speed(power)
            angle_to_me = angle_between(enemy.prev.x, enemy.prev.y, my_x, my_y)
            wave = Wave(
                origin_x=enemy.prev.x,
                origin_y=enemy.prev.y,
                fire_tick=enemy.prev.tick,
                bullet_vel=vel,
                direction_to_me=angle_to_me,
                power=power,
            )
            self.waves.append(wave)

    def update_waves(self, my_x: float, my_y: float, tick: int):
        """Remove passed waves and log their guess-factor hits."""
        remaining = []
        for w in self.waves:
            if w.has_passed(my_x, my_y, tick):
                # Log the GF where the wave intersected us
                gf = self._calc_gf(w, my_x, my_y)
                idx = self._gf_to_bin(gf)
                # Gaussian-smooth the hit into nearby bins
                for i in range(GF_BINS):
                    self.surf_stats[i] += max(0.0, 1.0 - 0.5 * abs(i - idx))
            else:
                remaining.append(w)
        self.waves = remaining

    def get_desired_movement(self, bot, enemy: EnemyState) -> tuple[float, float]:
        """Return (set_turn_left_degrees, set_forward_distance) for this tick.

        Strategy:
          - Orbit perpendicular to the enemy.
          - If a wave is approaching, pick the orbital direction (CW or CCW)
            that minimizes the danger-weighted GF bin.
          - Smooth wall avoidance to stay in the arena.
        """
        if not enemy.alive or enemy.last is None:
            return 0.0, 0.0

        ex, ey = enemy.last.x, enemy.last.y
        my_x, my_y = bot.x, bot.y

        # Pick orbital direction based on nearest wave danger
        closest_wave = self._closest_wave(my_x, my_y, bot.turn_number)
        if closest_wave is not None:
            # Try both directions
            cw_danger = self._predict_danger(
                closest_wave, bot, enemy, -1
            )
            ccw_danger = self._predict_danger(
                closest_wave, bot, enemy, 1
            )
            if cw_danger < ccw_danger:
                self.direction = -1
            elif ccw_danger < cw_danger:
                self.direction = 1
            # If equal, keep current direction (don't oscillate)

        # Compute perpendicular movement angle
        angle_to_enemy = angle_between(my_x, my_y, ex, ey)
        # Desired heading: perpendicular to enemy, in our orbital direction
        desired_heading = normalize_abs(angle_to_enemy + 90.0 * self.direction)

        # Wall smoothing: if desired heading takes us into a wall, adjust
        desired_heading = self._wall_smooth(
            bot, my_x, my_y, desired_heading,
            bot.arena_width, bot.arena_height
        )

        # Turn toward desired heading
        turn_angle = normalize_rel(desired_heading - bot.direction)

        # If the turn is too large, go backward instead (reverse)
        forward_dist = float("inf")
        if abs(turn_angle) > 90:
            # Reverse: flip heading and go backward
            turn_angle = normalize_rel(turn_angle + 180.0)
            forward_dist = float("-inf")

        return turn_angle, forward_dist

    def _closest_wave(self, my_x: float, my_y: float, tick: int) -> Optional[Wave]:
        """Return the wave closest to hitting us."""
        best = None
        best_time = float("inf")
        for w in self.waves:
            dist = math.hypot(my_x - w.origin_x, my_y - w.origin_y)
            remaining = dist - w.radius(tick)
            if remaining > 0:
                eta = remaining / w.bullet_vel
                if eta < best_time:
                    best_time = eta
                    best = w
        return best

    def _predict_danger(self, wave: Wave, bot, enemy: EnemyState,
                        direction: int) -> float:
        """Simulate moving in `direction` for a few ticks and evaluate danger."""
        # Simple: predict where we'd be after the wave arrives
        ex, ey = enemy.last.x, enemy.last.y
        my_x, my_y = bot.x, bot.y
        my_heading = bot.direction
        my_speed = bot.speed

        ticks_ahead = max(1, int(
            (math.hypot(my_x - wave.origin_x, my_y - wave.origin_y)
             - wave.radius(bot.turn_number)) / wave.bullet_vel
        ))
        ticks_ahead = min(ticks_ahead, 40)

        # Simple kinematic simulation
        px, py = my_x, my_y
        heading = my_heading
        speed = my_speed
        for _ in range(ticks_ahead):
            angle_to_enemy = angle_between(px, py, ex, ey)
            desired = normalize_abs(angle_to_enemy + 90.0 * direction)
            turn = normalize_rel(desired - heading)
            going_forward = True
            if abs(turn) > 90:
                turn = normalize_rel(turn + 180.0)
                going_forward = False

            max_turn = 10.0 - 0.75 * abs(speed)
            turn = clamp(turn, -max_turn, max_turn)
            heading = normalize_abs(heading + turn)

            if going_forward:
                speed = min(speed + ACCELERATION, MAX_SPEED)
            else:
                speed = max(speed - ACCELERATION, -MAX_SPEED)

            px, py = project(px, py, heading, speed if going_forward else -abs(speed))
            # Clamp to arena
            px = clamp(px, BOT_RADIUS, bot.arena_width - BOT_RADIUS)
            py = clamp(py, BOT_RADIUS, bot.arena_height - BOT_RADIUS)

        # Calculate GF of predicted position
        gf = self._calc_gf(wave, px, py)
        idx = self._gf_to_bin(gf)
        # Danger = surf_stats value at that bin (smoothed)
        danger = 0.0
        for i in range(GF_BINS):
            weight = max(0.0, 1.0 - 0.4 * abs(i - idx))
            danger += self.surf_stats[i] * weight
        return danger

    def _calc_gf(self, wave: Wave, x: float, y: float) -> float:
        """Calculate the guess factor for position (x,y) relative to a wave."""
        angle_to_target = angle_between(wave.origin_x, wave.origin_y, x, y)
        offset = normalize_rel(angle_to_target - wave.direction_to_me)
        mea = math.degrees(max_escape_angle(wave.bullet_vel))
        if mea == 0:
            return 0.0
        return clamp(offset / mea, -1.0, 1.0)

    @staticmethod
    def _gf_to_bin(gf: float) -> int:
        """Convert guess factor [-1, 1] to bin index [0, GF_BINS-1]."""
        return int(round((gf + 1.0) / 2.0 * (GF_BINS - 1)))

    @staticmethod
    def _wall_smooth(bot, x: float, y: float, heading_deg: float,
                     arena_w: float, arena_h: float) -> float:
        """Adjust heading to avoid driving into walls."""
        stick = 120.0  # look-ahead distance
        for _ in range(36):  # try up to 180 degrees of adjustment
            px, py = project(x, y, heading_deg, stick)
            if (WALL_MARGIN < px < arena_w - WALL_MARGIN and
                    WALL_MARGIN < py < arena_h - WALL_MARGIN):
                return heading_deg
            # Rotate heading away from the wall
            heading_deg = normalize_abs(heading_deg + 5.0)
        return heading_deg  # fallback, shouldn't happen often


# ---------------------------------------------------------------------------
# GuessFactorGun — statistical targeting
# ---------------------------------------------------------------------------
class GuessFactorGun:
    """Guess-factor targeting with linear/circular prediction fallback.

    Approach:
      - For each shot, compute the max escape angle and divide it into GF_BINS.
      - Track virtual bullets: for each wave we fire, compute which GF bin the
        enemy actually ended up in, and increment that bin.
      - When aiming, pick the GF bin with the highest score and aim there.
      - When insufficient data, fall back to linear or circular prediction.
    """

    def __init__(self):
        self.gf_stats: list[float] = [0.0] * GF_BINS
        self.virtual_waves: list[dict] = []
        self.shots_fired: int = 0

    def reset_round(self):
        self.virtual_waves.clear()
        # gf_stats NOT cleared — learn across rounds

    def select_firepower(self, bot, enemy: EnemyState) -> float:
        """Choose firepower based on distance and our energy."""
        if not enemy.alive or enemy.last is None:
            return 0.0
        dist = math.hypot(bot.x - enemy.last.x, bot.y - enemy.last.y)
        my_energy = bot.energy

        # Don't fire if energy is very low (save for survival)
        if my_energy < 0.5:
            return 0.0
        # Conservative when low on energy
        if my_energy < 15:
            return MIN_FIREPOWER

        if dist < 150:
            return 3.0
        elif dist < 300:
            return 2.0
        elif dist < 500:
            return 1.5
        else:
            return 1.0

    def aim(self, bot, enemy: EnemyState, firepower: float) -> Optional[float]:
        """Return the absolute angle (degrees) to aim the gun, or None if can't aim.

        Uses guess-factor targeting if we have enough data, otherwise falls back
        to circular/linear prediction.
        """
        if not enemy.alive or enemy.last is None or firepower <= 0:
            return None

        ex, ey = enemy.last.x, enemy.last.y
        bv = bullet_speed(firepower)
        dist = math.hypot(bot.x - ex, bot.y - ey)

        # Direction from us to enemy
        angle_to_enemy = angle_between(bot.x, bot.y, ex, ey)

        if self.shots_fired >= 10 and max(self.gf_stats) > 0:
            # Use guess-factor targeting
            best_bin = self.gf_stats.index(max(self.gf_stats))
            best_gf = (best_bin / (GF_BINS - 1)) * 2.0 - 1.0
            mea = math.degrees(max_escape_angle(bv))
            aim_angle = normalize_abs(angle_to_enemy + best_gf * mea)
            return aim_angle

        # Fallback: circular/linear prediction
        return self._predictive_aim(bot, enemy, bv, dist)

    def _predictive_aim(self, bot, enemy: EnemyState,
                        bullet_vel: float, dist: float) -> Optional[float]:
        """Iterative prediction: simulate enemy movement and find intercept."""
        if enemy.last is None:
            return None

        ex, ey = enemy.last.x, enemy.last.y
        e_heading = enemy.last.direction
        e_speed = enemy.last.speed
        e_turn_rate = enemy.turn_rate_deg  # degrees per tick

        # Decide: linear (turn_rate ~ 0) or circular
        use_circular = abs(e_turn_rate) > 0.5

        # Iterative: guess time, simulate enemy, check if bullet arrives
        for ticks in range(1, 80):
            if use_circular:
                px, py = self._simulate_circular(
                    ex, ey, e_heading, e_speed, e_turn_rate, ticks,
                    bot.arena_width, bot.arena_height
                )
            else:
                px, py = self._simulate_linear(
                    ex, ey, e_heading, e_speed, ticks,
                    bot.arena_width, bot.arena_height
                )

            bullet_travel = bullet_vel * ticks
            target_dist = math.hypot(px - bot.x, py - bot.y)

            if bullet_travel >= target_dist - BOT_RADIUS:
                return angle_between(bot.x, bot.y, px, py)

        # Couldn't find intercept, aim directly
        return angle_between(bot.x, bot.y, ex, ey)

    @staticmethod
    def _simulate_linear(ex, ey, heading, speed, ticks, arena_w, arena_h):
        px, py = project(ex, ey, heading, speed * ticks)
        px = clamp(px, BOT_RADIUS, arena_w - BOT_RADIUS)
        py = clamp(py, BOT_RADIUS, arena_h - BOT_RADIUS)
        return px, py

    @staticmethod
    def _simulate_circular(ex, ey, heading, speed, turn_rate, ticks, arena_w, arena_h):
        px, py = ex, ey
        h = heading
        for _ in range(ticks):
            h = normalize_abs(h + turn_rate)
            px, py = project(px, py, h, speed)
            # Wall bounce: clamp and reverse if hitting wall
            if px <= BOT_RADIUS or px >= arena_w - BOT_RADIUS:
                px = clamp(px, BOT_RADIUS, arena_w - BOT_RADIUS)
            if py <= BOT_RADIUS or py >= arena_h - BOT_RADIUS:
                py = clamp(py, BOT_RADIUS, arena_h - BOT_RADIUS)
        return px, py

    def on_fire(self, bot, enemy: EnemyState, firepower: float):
        """Record a virtual wave when we fire."""
        if not enemy.alive or enemy.last is None:
            return
        ex, ey = enemy.last.x, enemy.last.y
        angle_to_enemy = angle_between(bot.x, bot.y, ex, ey)
        self.virtual_waves.append({
            "origin_x": bot.x,
            "origin_y": bot.y,
            "fire_tick": bot.turn_number,
            "bullet_vel": bullet_speed(firepower),
            "direction_to_enemy": angle_to_enemy,
            "enemy_x": ex,
            "enemy_y": ey,
        })
        self.shots_fired += 1

    def update_virtual_waves(self, enemy: EnemyState, tick: int):
        """Check if any virtual waves have reached the enemy, and log the GF."""
        if not enemy.alive or enemy.last is None:
            return
        ex, ey = enemy.last.x, enemy.last.y
        remaining = []
        for vw in self.virtual_waves:
            elapsed = tick - vw["fire_tick"]
            traveled = vw["bullet_vel"] * elapsed
            dist_to_enemy = math.hypot(ex - vw["origin_x"], ey - vw["origin_y"])

            if traveled >= dist_to_enemy + BOT_RADIUS:
                # Wave has passed enemy — record GF
                actual_angle = angle_between(vw["origin_x"], vw["origin_y"], ex, ey)
                offset = normalize_rel(actual_angle - vw["direction_to_enemy"])
                mea = math.degrees(max_escape_angle(vw["bullet_vel"]))
                if mea > 0:
                    gf = clamp(offset / mea, -1.0, 1.0)
                    idx = int(round((gf + 1.0) / 2.0 * (GF_BINS - 1)))
                    # Gaussian spread
                    for i in range(GF_BINS):
                        self.gf_stats[i] += max(0.0, 1.0 - 0.5 * abs(i - idx))
            else:
                remaining.append(vw)
        self.virtual_waves = remaining


# ---------------------------------------------------------------------------
# Nexus — main bot
# ---------------------------------------------------------------------------
class Nexus(Bot):
    def __init__(self):
        bot_info = BotInfo(
            name="Nexus",
            version="1.0.0",
            authors=["kgatilin"],
            description="Wave surfing + guess-factor targeting",
            platform="Python",
            programming_lang="Python 3",
            game_types={"classic", "1v1", "melee"},
        )
        super().__init__(bot_info)
        self.enemy = EnemyState()
        self.surfer = WaveSurfer()
        self.gun = GuessFactorGun()
        self._radar_direction_mult = 1  # for radar oscillation

    # --- Lifecycle -----------------------------------------------------------

    def run(self):
        # Set independent movement
        self.adjust_gun_for_body_turn = True
        self.adjust_radar_for_body_turn = True
        self.adjust_radar_for_gun_turn = True

        # Colors
        self.body_color = Color.from_hex("#1A1A2E")
        self.turret_color = Color.from_hex("#16213E")
        self.radar_color = Color.from_hex("#0F3460")
        self.bullet_color = Color.from_hex("#E94560")
        self.scan_color = Color.from_hex("#533483")

        # Initial radar spin to find the enemy
        self.set_turn_radar_left(float("inf"))

        while self.running:
            self._do_movement()
            self._do_gun()
            self.go()

    def on_round_started(self, e):
        self.enemy.reset()
        self.surfer.reset_round()
        self.gun.reset_round()
        self._radar_direction_mult = 1

    def on_scanned_bot(self, e):
        # Update enemy state
        self.enemy.update(e.x, e.y, e.energy, e.direction, e.speed,
                          self.turn_number)

        # Check for enemy fire (wave surfing)
        self.surfer.check_enemy_fire(self.enemy, self.x, self.y,
                                     self.turn_number)

        # Update virtual waves for guess-factor gun
        self.gun.update_virtual_waves(self.enemy, self.turn_number)

        # Radar lock: narrow oscillation on the enemy
        self._lock_radar(e)

    def on_hit_by_bullet(self, e):
        # Reverse orbital direction when hit — adds unpredictability
        self.surfer.direction *= -1

    def on_hit_wall(self, e):
        # Reverse direction on wall hit
        self.surfer.direction *= -1

    def on_hit_bot(self, e):
        # If we ram into the enemy, reverse and fire
        if self.energy > 1.0:
            self.set_fire(MAX_FIREPOWER)
        self.surfer.direction *= -1

    def on_bullet_hit(self, e):
        # Our bullet hit — we gain energy, good
        pass

    # --- Radar ---------------------------------------------------------------

    def _lock_radar(self, e):
        """Tight 1v1 radar lock with narrow oscillation."""
        radar_bearing = self.radar_bearing_to(e.x, e.y)
        # Add a small extra sweep to keep the enemy in the scan arc
        extra = 5.0 * (1 if radar_bearing >= 0 else -1)
        self.set_turn_radar_left(radar_bearing + extra)

    # --- Movement ------------------------------------------------------------

    def _do_movement(self):
        """Wave-surfing movement."""
        # Update passed waves
        self.surfer.update_waves(self.x, self.y, self.turn_number)

        if not self.enemy.alive or self.enemy.last is None:
            # No enemy data yet — spin and wait
            return

        turn_deg, forward_dist = self.surfer.get_desired_movement(self, self.enemy)
        self.set_turn_left(turn_deg)
        self.set_forward(forward_dist)

    # --- Gun -----------------------------------------------------------------

    def _do_gun(self):
        """Guess-factor targeting."""
        if not self.enemy.alive or self.enemy.last is None:
            return

        firepower = self.gun.select_firepower(self, self.enemy)
        if firepower <= 0:
            return

        aim_angle = self.gun.aim(self, self.enemy, firepower)
        if aim_angle is None:
            return

        # Turn gun to aim_angle
        gun_turn = normalize_rel(aim_angle - self.gun_direction)
        self.set_turn_gun_left(gun_turn)

        # Fire if gun is approximately aimed (within 2 degrees) and gun is cool
        if abs(gun_turn) < 3.0 and self.gun_heat == 0:
            fired = self.set_fire(firepower)
            if fired:
                self.gun.on_fire(self, self.enemy, firepower)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    bot = Nexus()
    bot.start()
