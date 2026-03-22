"""Pickle Ratings — TrueSkill-style Bayesian rating engine for doubles pickleball.

This module contains all rating computation logic, separated from Streamlit UI concerns.
It takes a pandas DataFrame of games and returns rating results.

Assumptions documented inline:
- Additive team model: team_μ = μ_1 + μ_2. No partner synergy modeled yet.
  Future extension: add a pair-specific δ_ij residual term.
- Margin of victory is a secondary signal layered on top of the base
  win/loss update. It can be disabled entirely via MARGIN_WEIGHT=0.
- Inactivity inflates uncertainty (σ), NOT skill (μ). A player who hasn't
  played in weeks isn't assumed worse — we're just less sure of their level.
- Trend (PR change over last N games) is a UI convenience metric only,
  not a statistically rigorous signal.
"""

import math
from collections import defaultdict
from datetime import date
from dataclasses import dataclass

import pandas as pd


# ---------------------------------------------------------------------------
# Parameters — all tunable constants in one place
# ---------------------------------------------------------------------------

@dataclass
class RatingParams:
    """All tunable parameters for the rating engine.

    Structured so you can quickly compare configurations:
        no margin:       RatingParams(margin_weight=0.0)
        moderate margin: RatingParams()  (defaults)
        stronger margin: RatingParams(margin_weight=0.8)
    """
    mu_initial: float = 25.0       # Starting skill estimate for all players
    sigma_initial: float = 25.0 / 3.0  # Starting uncertainty (~8.333)
    beta: float = 25.0 / 6.0      # Per-game performance noise (~4.167)
    sigma_floor: float = 1.0      # Minimum σ — prevents uncertainty from collapsing to zero

    # Margin-of-victory influence (set margin_weight=0 to disable)
    margin_weight: float = 0.4    # Strength of margin influence (0=disabled, 0.4=moderate, 0.8=strong)
    margin_max: float = 11        # Reference max margin for log scaling (typical pickleball game-to)
    margin_cap: float = 1.5       # Hard upper bound on margin multiplier

    # Inactivity: σ inflates after prolonged absence (μ unchanged — absence ≠ skill loss)
    inactivity_days: int = 14     # Grace period before σ inflation begins
    tau: float = 0.5              # σ inflation rate per inactivity period

    # Display — PR = max(0, μ / display_scale). σ drives confidence, not the number.
    display_scale: float = 10.0   # Divisor for μ→PR mapping. Easy to recalibrate.
    provisional_sigma_threshold: float = 5.0  # σ above this → "Provisional" rating
    min_partner_games: int = 3    # Minimum games together to qualify as "best partner"


DEFAULT_PARAMS = RatingParams()


# ---------------------------------------------------------------------------
# Math helpers
# ---------------------------------------------------------------------------

def norm_pdf(x: float) -> float:
    """Standard normal probability density function φ(x)."""
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def norm_cdf(x: float) -> float:
    """Standard normal cumulative distribution function Φ(x)."""
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def margin_factor(score_a: int, score_b: int, params: RatingParams = DEFAULT_PARAMS) -> float:
    """Compute margin-of-victory multiplier with diminishing returns and hard cap.

    Returns 1.0 when margin_weight is 0 (disabled).
    Formula: 1 + weight * ln(1 + |margin|) / ln(1 + margin_max), capped at margin_cap.
    """
    if params.margin_weight == 0.0:
        return 1.0
    margin = abs(score_a - score_b)
    if margin == 0:
        return 1.0
    factor = 1.0 + params.margin_weight * math.log(1.0 + margin) / math.log(1.0 + params.margin_max)
    return min(factor, params.margin_cap)


# ---------------------------------------------------------------------------
# Display helpers
# ---------------------------------------------------------------------------

def display_pr(mu: float, sigma: float, params: RatingParams = DEFAULT_PARAMS) -> float:
    """Public rating: μ / display_scale.

    σ is intentionally excluded from the displayed number. Uncertainty is
    communicated separately via the Provisional flag and confidence_level().
    """
    return max(0.0, mu / params.display_scale)


def confidence_level(sigma: float, params: RatingParams = DEFAULT_PARAMS) -> str:
    """Return a human-readable confidence label based on σ.

    Thresholds are relative to sigma_initial:
        σ > 60% of σ_initial → Low  (few games, high uncertainty)
        σ > 30% of σ_initial → Medium
        σ ≤ 30% of σ_initial → High (well-established rating)
    """
    if sigma > 0.6 * params.sigma_initial:
        return "Low"
    if sigma > 0.3 * params.sigma_initial:
        return "Medium"
    return "High"


def rating_tier(pr: float, provisional: bool) -> str:
    """Assign a fun tier title based on Pickle Rating.

    Thresholds aligned to μ-only display scale where new players start at 2.50.
    """
    if provisional:
        return "❓ Provisional"
    if pr >= 4.0:
        return "🏆 Pickle Prodigy"
    if pr >= 3.0:
        return "🔥 Dink Deity"
    if pr >= 2.5:
        return "🏓 Kitchen Regular"
    if pr >= 2.0:
        return "🌱 Brine Beginner"
    return "🥒 Fresh Cucumber"


# ---------------------------------------------------------------------------
# Core rating engine
# ---------------------------------------------------------------------------

def compute_ratings(games_df: pd.DataFrame, params: RatingParams = DEFAULT_PARAMS):
    """Compute TrueSkill-style ratings from all scored games.

    The matchup model uses effective performance variance for each team comparison:
        c² = Σ σ_i² (all 4 players) + 4β²
    where β² is per-player performance noise. Each player contributes their own
    skill uncertainty (σ_i²) plus one β² of game-to-game performance variance.
    The 4β² term (one per player) ensures that even when all σ values are small,
    there's still meaningful randomness in outcomes — this is the "on any given day"
    factor. c is then used to normalize the skill difference into a z-score.

    Update equations (Team A won perspective, t = (team_A_μ - team_B_μ) / c):
        v = φ(t) / Φ(t)           — truncated Gaussian mean correction
        w = v · (v + t)            — truncated Gaussian variance correction (always ≥ 0)

        For each winner i:
            μ_i  ← μ_i  + mf · (σ_i² / c) · v
            σ_i² ← σ_i² · (1 - (σ_i² / c²) · w)
            σ_i  ← max(√σ_i², σ_floor)

        For each loser j:
            μ_j  ← μ_j  - mf · (σ_j² / c) · v
            σ_j² ← σ_j² · (1 - (σ_j² / c²) · w)
            σ_j  ← max(√σ_j², σ_floor)

    The variance update is the standard TrueSkill factor: σ² is multiplied by
    (1 - σ²/c² · w). Since 0 ≤ w and 0 < σ²/c² < 1, the factor is in (0, 1],
    so σ always shrinks (more information → less uncertainty). The σ_floor
    prevents collapse to zero.

    Args:
        games_df: DataFrame with columns matching GAME_COLS schema.
        params: Tunable rating parameters.

    Returns:
        ratings_df: DataFrame with per-player stats (PR, trend, record, etc.)
        eval_df: DataFrame with per-game evaluation metrics
        eval_summary: dict with aggregate evaluation metrics
    """
    # --- Filter to scored games only ---
    scored = games_df.dropna(subset=["Score A", "Score B"]).copy()
    if scored.empty:
        return pd.DataFrame(), pd.DataFrame(), {}

    # --- Deterministic chronological order: Date then Game number ---
    scored = scored.sort_values(["Date", "Game"]).reset_index(drop=True)

    # --- Player state: μ and σ per player ---
    mu = {}       # player -> current μ
    sigma = {}    # player -> current σ
    last_game_date = {}  # player -> ISO date string of last scored game

    # --- Tracking accumulators ---
    wins = defaultdict(int)
    losses = defaultdict(int)
    point_diff_total = defaultdict(float)
    games_played = defaultdict(int)
    partner_wins = defaultdict(lambda: defaultdict(int))
    partner_games = defaultdict(lambda: defaultdict(int))

    # --- For trend: track PR after each game per player ---
    # Trend is UI-only, not a rigorous metric.
    pr_history = defaultdict(list)

    # --- Evaluation: per-game metrics ---
    eval_rows = []

    def _ensure_player(name: str):
        """Initialize a player if not yet seen."""
        if name not in mu:
            mu[name] = params.mu_initial
            sigma[name] = params.sigma_initial

    def _apply_inactivity(name: str, current_date: str):
        """Inflate σ for inactive players. μ is never changed by inactivity."""
        if name not in last_game_date:
            return
        prev = date.fromisoformat(last_game_date[name])
        curr = date.fromisoformat(current_date)
        days_inactive = (curr - prev).days
        if days_inactive > params.inactivity_days:
            periods = (days_inactive - params.inactivity_days) / params.inactivity_days
            sigma[name] = min(sigma[name] + params.tau * periods, params.sigma_initial)

    # --- Main loop: process each scored game chronologically ---
    for _, row in scored.iterrows():
        game_date = str(row["Date"])
        score_a = int(row["Score A"])
        score_b = int(row["Score B"])
        team_a_players = [str(row["Team A P1"]), str(row["Team A P2"])]
        team_b_players = [str(row["Team B P1"]), str(row["Team B P2"])]
        all_players = team_a_players + team_b_players

        # Initialize any new players
        for p in all_players:
            _ensure_player(p)

        # Apply inactivity σ inflation before this game's update
        for p in all_players:
            _apply_inactivity(p, game_date)

        # --- Compute matchup parameters ---
        # c² = sum of all 4 players' σ² + 4β² (one β² performance noise per player)
        c_squared = sum(sigma[p] ** 2 for p in all_players) + 4.0 * params.beta ** 2
        c = math.sqrt(c_squared)

        # Team skill difference: (μ_1 + μ_2) - (μ_3 + μ_4)
        # Additive team model — no partner synergy yet
        team_a_mu = mu[team_a_players[0]] + mu[team_a_players[1]]
        team_b_mu = mu[team_b_players[0]] + mu[team_b_players[1]]
        t = (team_a_mu - team_b_mu) / c

        # Predicted win probability for Team A (pre-update)
        pred_p_a_wins = norm_cdf(t)

        # --- Determine outcome ---
        if score_a == score_b:
            # Ties: minimal update (rare in pickleball, keep isolated)
            outcome = 0.5
            eval_rows.append({
                "Date": game_date,
                "Game": int(row["Game"]),
                "Predicted_P": pred_p_a_wins,
                "Outcome": outcome,
                "LogLoss": None,
                "BrierScore": (pred_p_a_wins - outcome) ** 2,
            })
            for p in all_players:
                games_played[p] += 1
                point_diff_total[p] += 0.0
                last_game_date[p] = game_date
                pr_history[p].append(display_pr(mu[p], sigma[p], params))
            # Track partner games (no win credit)
            for p in team_a_players:
                partner = [x for x in team_a_players if x != p][0]
                partner_games[p][partner] += 1
            for p in team_b_players:
                partner = [x for x in team_b_players if x != p][0]
                partner_games[p][partner] += 1
            continue

        # Team A won or lost
        a_won = score_a > score_b
        actual_outcome = 1.0 if a_won else 0.0

        # Evaluation metrics (computed before update, using pre-game ratings)
        pred_clipped = max(0.01, min(0.99, pred_p_a_wins))
        log_loss = -(
            actual_outcome * math.log(pred_clipped)
            + (1.0 - actual_outcome) * math.log(1.0 - pred_clipped)
        )
        brier = (pred_p_a_wins - actual_outcome) ** 2

        eval_rows.append({
            "Date": game_date,
            "Game": int(row["Game"]),
            "Predicted_P": pred_p_a_wins,
            "Outcome": actual_outcome,
            "LogLoss": log_loss,
            "BrierScore": brier,
        })

        # --- TrueSkill update ---
        # Truncated Gaussian factors (always computed from Team A's perspective)
        # If Team A won: v = φ(t)/Φ(t), w = v·(v+t)
        # If Team B won: flip sign — equivalent to v = φ(-t)/Φ(-t), w = v·(v-t)
        if a_won:
            v = norm_pdf(t) / max(norm_cdf(t), 1e-10)
            w = v * (v + t)
        else:
            v = norm_pdf(-t) / max(norm_cdf(-t), 1e-10)
            w = v * (v - t)

        mf = margin_factor(score_a, score_b, params)

        winner_players = team_a_players if a_won else team_b_players
        loser_players = team_b_players if a_won else team_a_players

        for p in winner_players:
            sigma_sq = sigma[p] ** 2
            # Mean shift: proportional to player's own uncertainty
            mu[p] = mu[p] + mf * (sigma_sq / c) * v
            # Variance reduction: σ² shrinks by factor (1 - σ²/c² · w)
            new_sigma_sq = sigma_sq * (1.0 - (sigma_sq / c_squared) * w)
            sigma[p] = max(math.sqrt(max(new_sigma_sq, 0.0)), params.sigma_floor)

        for p in loser_players:
            sigma_sq = sigma[p] ** 2
            # Mean shift: negative direction for losers
            mu[p] = mu[p] - mf * (sigma_sq / c) * v
            # Variance reduction: same formula (w is always positive)
            new_sigma_sq = sigma_sq * (1.0 - (sigma_sq / c_squared) * w)
            sigma[p] = max(math.sqrt(max(new_sigma_sq, 0.0)), params.sigma_floor)

        # --- Track stats ---
        game_margin = score_a - score_b  # positive if A won
        for p in team_a_players:
            games_played[p] += 1
            point_diff_total[p] += game_margin
            last_game_date[p] = game_date
            if a_won:
                wins[p] += 1
            else:
                losses[p] += 1
            pr_history[p].append(display_pr(mu[p], sigma[p], params))
            partner = [x for x in team_a_players if x != p][0]
            partner_games[p][partner] += 1
            if a_won:
                partner_wins[p][partner] += 1

        for p in team_b_players:
            games_played[p] += 1
            point_diff_total[p] += -game_margin
            last_game_date[p] = game_date
            if not a_won:
                wins[p] += 1
            else:
                losses[p] += 1
            pr_history[p].append(display_pr(mu[p], sigma[p], params))
            partner = [x for x in team_b_players if x != p][0]
            partner_games[p][partner] += 1
            if not a_won:
                partner_wins[p][partner] += 1

    # --- Build ratings DataFrame ---
    rows = []
    for player in sorted(mu.keys()):
        gp = games_played[player]
        if gp == 0:
            continue
        pr = display_pr(mu[player], sigma[player], params)
        w = wins[player]
        l = losses[player]
        win_pct = (w / gp * 100.0) if gp > 0 else 0.0
        avg_diff = point_diff_total[player] / gp if gp > 0 else 0.0

        # Trend: PR change over last 5 games (UI convenience, not rigorous).
        # Only computed with 6+ data points — fewer than that is too noisy to display.
        history = pr_history[player]
        if len(history) >= 6:
            trend = history[-1] - history[-6]
        else:
            trend = 0.0

        # Best partner: highest win rate among partners with enough games
        best_partner = "—"
        best_partner_rate = -1.0
        for partner_name, pg in partner_games[player].items():
            if pg >= params.min_partner_games:
                pw = partner_wins[player].get(partner_name, 0)
                rate = pw / pg
                if rate > best_partner_rate:
                    best_partner_rate = rate
                    best_partner = partner_name

        provisional = sigma[player] > params.provisional_sigma_threshold
        conf = confidence_level(sigma[player], params)

        rows.append({
            "Player": player,
            "PR": round(pr, 2),
            "Trend": round(trend, 2),
            "Mu": round(mu[player], 2),
            "Sigma": round(sigma[player], 2),
            "Confidence": conf,
            "Wins": w,
            "Losses": l,
            "Win %": round(win_pct, 1),
            "Avg Diff": round(avg_diff, 1),
            "Best Partner": best_partner,
            "Games": gp,
            "Provisional": provisional,
        })

    ratings_df = pd.DataFrame(rows)
    if not ratings_df.empty:
        ratings_df = ratings_df.sort_values("PR", ascending=False).reset_index(drop=True)

    # --- Evaluation DataFrame ---
    eval_df = pd.DataFrame(eval_rows)

    # --- Aggregate evaluation metrics ---
    eval_summary = {}
    if not eval_df.empty:
        valid_eval = eval_df.dropna(subset=["LogLoss"])
        if not valid_eval.empty:
            eval_summary["mean_log_loss"] = round(valid_eval["LogLoss"].mean(), 4)
            eval_summary["mean_brier"] = round(valid_eval["BrierScore"].mean(), 4)
            # Accuracy: % of games where favored team (P > 0.5) actually won
            favored_correct = (
                ((valid_eval["Predicted_P"] > 0.5) & (valid_eval["Outcome"] == 1.0))
                | ((valid_eval["Predicted_P"] < 0.5) & (valid_eval["Outcome"] == 0.0))
            )
            eval_summary["accuracy"] = round(favored_correct.mean() * 100.0, 1)
            # Calibration bins: group predictions into 5 bins, compare predicted vs actual
            bins = [(0, 0.2), (0.2, 0.4), (0.4, 0.6), (0.6, 0.8), (0.8, 1.0)]
            cal_rows = []
            for lo, hi in bins:
                mask = (valid_eval["Predicted_P"] >= lo) & (valid_eval["Predicted_P"] < hi)
                subset = valid_eval[mask]
                if not subset.empty:
                    cal_rows.append({
                        "Bin": f"{lo:.0%}–{hi:.0%}",
                        "Predicted": round(subset["Predicted_P"].mean() * 100, 1),
                        "Actual": round(subset["Outcome"].mean() * 100, 1),
                        "Games": len(subset),
                    })
            eval_summary["calibration"] = cal_rows

    return ratings_df, eval_df, eval_summary
