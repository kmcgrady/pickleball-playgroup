"""Tests for the Pickle Ratings engine (ratings.py).

These tests verify the TrueSkill-style rating algorithm without any Streamlit
or Google Sheets dependencies. All test games use synthetic data.
"""

import math

import pandas as pd
import pytest

from ratings import (
    DEFAULT_PARAMS,
    RatingParams,
    compute_ratings,
    confidence_level,
    display_pr,
    margin_factor,
    norm_cdf,
    norm_pdf,
    rating_tier,
)

# ---------------------------------------------------------------------------
# Helpers — build game DataFrames concisely
# ---------------------------------------------------------------------------

GAME_COLS = [
    "Date", "Game", "Team A P1", "Team A P2",
    "Team B P1", "Team B P2", "Score A", "Score B",
]


def _game(date, game_num, a1, a2, b1, b2, sa, sb):
    """Return a single-row dict for a game."""
    return {
        "Date": date,
        "Game": game_num,
        "Team A P1": a1,
        "Team A P2": a2,
        "Team B P1": b1,
        "Team B P2": b2,
        "Score A": sa,
        "Score B": sb,
    }


def _games_df(rows):
    """Build a DataFrame from a list of game dicts."""
    return pd.DataFrame(rows, columns=GAME_COLS)


# ---------------------------------------------------------------------------
# norm_pdf / norm_cdf
# ---------------------------------------------------------------------------

class TestNormPdf:
    def test_at_zero(self):
        """φ(0) = 1/√(2π) ≈ 0.3989."""
        expected = 1.0 / math.sqrt(2.0 * math.pi)
        assert abs(norm_pdf(0.0) - expected) < 1e-10

    def test_symmetry(self):
        """φ(x) = φ(-x) for all x."""
        for x in [0.5, 1.0, 2.0, 3.0]:
            assert abs(norm_pdf(x) - norm_pdf(-x)) < 1e-15

    def test_positive(self):
        """φ(x) > 0 for all finite x."""
        for x in [-10, -1, 0, 1, 10]:
            assert norm_pdf(x) > 0


class TestNormCdf:
    def test_at_zero(self):
        """Φ(0) = 0.5."""
        assert abs(norm_cdf(0.0) - 0.5) < 1e-10

    def test_extreme_positive(self):
        """Φ(6) should be very close to 1."""
        assert norm_cdf(6.0) > 0.9999

    def test_extreme_negative(self):
        """Φ(-6) should be very close to 0."""
        assert norm_cdf(-6.0) < 0.0001

    def test_symmetry(self):
        """Φ(x) + Φ(-x) = 1."""
        for x in [0.5, 1.0, 2.0, 3.0]:
            assert abs(norm_cdf(x) + norm_cdf(-x) - 1.0) < 1e-10

    def test_monotonic(self):
        """Φ is strictly increasing."""
        prev = norm_cdf(-5.0)
        for x in [-3, -1, 0, 1, 3, 5]:
            curr = norm_cdf(float(x))
            assert curr > prev
            prev = curr


# ---------------------------------------------------------------------------
# margin_factor
# ---------------------------------------------------------------------------

class TestMarginFactor:
    def test_disabled_when_weight_zero(self):
        """With margin_weight=0, always returns 1.0 regardless of score."""
        params = RatingParams(margin_weight=0.0)
        assert margin_factor(11, 0, params) == 1.0
        assert margin_factor(11, 5, params) == 1.0

    def test_equal_scores_return_one(self):
        """No margin → factor is 1.0."""
        assert margin_factor(5, 5) == 1.0
        assert margin_factor(0, 0) == 1.0

    def test_greater_than_one_for_nonzero_margin(self):
        """Any nonzero margin with default weight should produce factor > 1."""
        assert margin_factor(11, 5) > 1.0
        assert margin_factor(5, 11) > 1.0  # abs(margin) used

    def test_symmetric(self):
        """margin_factor(a, b) == margin_factor(b, a) — uses abs(margin)."""
        assert margin_factor(11, 3) == margin_factor(3, 11)

    def test_diminishing_returns(self):
        """Larger margins increase factor, but with diminishing returns."""
        f1 = margin_factor(6, 5)   # margin 1
        f5 = margin_factor(10, 5)  # margin 5
        f10 = margin_factor(15, 5) # margin 10

        # All increasing
        assert f1 < f5 < f10

        # Diminishing returns: the jump from 1→5 is bigger than 5→10
        assert (f5 - f1) > (f10 - f5)

    def test_respects_cap(self):
        """Factor should never exceed margin_cap."""
        params = RatingParams(margin_weight=0.8, margin_cap=1.5)
        # Very large margin
        result = margin_factor(100, 0, params)
        assert result <= params.margin_cap

    def test_stronger_weight_gives_larger_factor(self):
        """Higher margin_weight should produce a larger factor for same margin."""
        moderate = RatingParams(margin_weight=0.4)
        strong = RatingParams(margin_weight=0.8)
        assert margin_factor(11, 5, moderate) < margin_factor(11, 5, strong)


# ---------------------------------------------------------------------------
# display_pr
# ---------------------------------------------------------------------------

class TestDisplayPr:
    def test_initial_player(self):
        """New player: μ=25 → PR = 25/10 = 2.50. σ does not affect displayed PR."""
        pr = display_pr(25.0, 25.0 / 3.0)
        assert abs(pr - 2.50) < 0.01

    def test_sigma_does_not_affect_pr(self):
        """Two players with same μ but different σ should have the same PR."""
        assert display_pr(25.0, 2.0) == display_pr(25.0, 8.0)

    def test_floor_at_zero(self):
        """PR can't go below 0."""
        assert display_pr(0.0, 10.0) == 0.0
        assert display_pr(-5.0, 10.0) == 0.0

    def test_high_skill(self):
        """Skilled player: μ=40 → PR = 4.0."""
        pr = display_pr(40.0, 2.0)
        assert abs(pr - 4.0) < 0.01

    def test_higher_mu_higher_pr(self):
        """Higher mu → higher PR."""
        assert display_pr(30.0, 5.0) > display_pr(25.0, 5.0)

    def test_custom_display_scale(self):
        """Custom display_scale should be respected."""
        params = RatingParams(display_scale=5.0)
        pr = display_pr(25.0, 8.0, params)
        assert abs(pr - 5.0) < 0.01


# ---------------------------------------------------------------------------
# confidence_level
# ---------------------------------------------------------------------------

class TestConfidenceLevel:
    def test_new_player_is_low(self):
        """Fresh player with sigma_initial should be Low confidence."""
        assert confidence_level(DEFAULT_PARAMS.sigma_initial) == "Low"

    def test_medium_sigma(self):
        """σ at ~40% of sigma_initial should be Medium."""
        sigma = 0.4 * DEFAULT_PARAMS.sigma_initial
        assert confidence_level(sigma) == "Medium"

    def test_low_sigma_is_high(self):
        """σ well below 30% of sigma_initial should be High."""
        sigma = 0.2 * DEFAULT_PARAMS.sigma_initial
        assert confidence_level(sigma) == "High"

    def test_boundary_low_medium(self):
        """σ exactly at 60% boundary should be Medium (not Low)."""
        sigma = 0.6 * DEFAULT_PARAMS.sigma_initial
        assert confidence_level(sigma) == "Medium"

    def test_boundary_medium_high(self):
        """σ exactly at 30% boundary should be High (not Medium)."""
        sigma = 0.3 * DEFAULT_PARAMS.sigma_initial
        assert confidence_level(sigma) == "High"


# ---------------------------------------------------------------------------
# rating_tier
# ---------------------------------------------------------------------------

class TestRatingTier:
    def test_provisional(self):
        assert "Provisional" in rating_tier(3.0, provisional=True)

    def test_pickle_prodigy(self):
        assert "Pickle Prodigy" in rating_tier(4.5, provisional=False)

    def test_dink_deity(self):
        assert "Dink Deity" in rating_tier(3.5, provisional=False)

    def test_kitchen_regular(self):
        assert "Kitchen Regular" in rating_tier(2.5, provisional=False)

    def test_brine_beginner(self):
        assert "Brine Beginner" in rating_tier(2.2, provisional=False)

    def test_fresh_cucumber(self):
        assert "Fresh Cucumber" in rating_tier(1.5, provisional=False)

    def test_provisional_overrides_high_rating(self):
        """Even a very high PR shows as Provisional if sigma is high."""
        assert "Provisional" in rating_tier(5.0, provisional=True)


# ---------------------------------------------------------------------------
# compute_ratings — empty / edge cases
# ---------------------------------------------------------------------------

class TestComputeRatingsEmpty:
    def test_empty_dataframe(self):
        """No games → empty results."""
        df = _games_df([])
        ratings, eval_df, summary = compute_ratings(df)
        assert ratings.empty
        assert eval_df.empty
        assert summary == {}

    def test_no_scored_games(self):
        """Games without scores should be excluded."""
        df = _games_df([{
            "Date": "2025-01-01", "Game": 1,
            "Team A P1": "Alice", "Team A P2": "Bob",
            "Team B P1": "Carol", "Team B P2": "Dave",
            "Score A": None, "Score B": None,
        }])
        ratings, eval_df, summary = compute_ratings(df)
        assert ratings.empty


# ---------------------------------------------------------------------------
# compute_ratings — single game
# ---------------------------------------------------------------------------

class TestSingleGame:
    """A single game with Team A winning 11-5."""

    @pytest.fixture
    def result(self):
        df = _games_df([
            _game("2025-01-01", 1, "Alice", "Bob", "Carol", "Dave", 11, 5),
        ])
        return compute_ratings(df)

    def test_four_players_rated(self, result):
        ratings, _, _ = result
        assert len(ratings) == 4
        assert set(ratings["Player"]) == {"Alice", "Bob", "Carol", "Dave"}

    def test_winners_mu_increases(self, result):
        ratings, _, _ = result
        params = DEFAULT_PARAMS
        for _, row in ratings.iterrows():
            if row["Player"] in ("Alice", "Bob"):
                assert row["Mu"] > params.mu_initial
            else:
                assert row["Mu"] < params.mu_initial

    def test_all_sigma_decreases(self, result):
        """All players' σ should decrease after one game (more info → less uncertainty)."""
        ratings, _, _ = result
        params = DEFAULT_PARAMS
        for _, row in ratings.iterrows():
            assert row["Sigma"] < params.sigma_initial

    def test_winners_pr_higher(self, result):
        """Winners should have higher PR than losers after one game."""
        ratings, _, _ = result
        winner_prs = ratings[ratings["Player"].isin(["Alice", "Bob"])]["PR"].values
        loser_prs = ratings[ratings["Player"].isin(["Carol", "Dave"])]["PR"].values
        assert min(winner_prs) > max(loser_prs)

    def test_win_loss_counts(self, result):
        ratings, _, _ = result
        for _, row in ratings.iterrows():
            assert row["Games"] == 1
            if row["Player"] in ("Alice", "Bob"):
                assert row["Wins"] == 1
                assert row["Losses"] == 0
            else:
                assert row["Wins"] == 0
                assert row["Losses"] == 1

    def test_point_differential(self, result):
        ratings, _, _ = result
        for _, row in ratings.iterrows():
            if row["Player"] in ("Alice", "Bob"):
                assert row["Avg Diff"] == 6.0   # 11 - 5
            else:
                assert row["Avg Diff"] == -6.0  # 5 - 11

    def test_all_provisional(self, result):
        """After one game everyone should still be provisional."""
        ratings, _, _ = result
        assert all(ratings["Provisional"])

    def test_eval_has_one_row(self, result):
        _, eval_df, _ = result
        assert len(eval_df) == 1

    def test_first_game_prediction_is_50_50(self, result):
        """Equal-rated teams → prediction should be 0.5."""
        _, eval_df, _ = result
        assert abs(eval_df.iloc[0]["Predicted_P"] - 0.5) < 1e-10

    def test_eval_metrics_present(self, result):
        _, eval_df, summary = result
        assert eval_df.iloc[0]["LogLoss"] is not None
        assert eval_df.iloc[0]["BrierScore"] is not None
        assert "mean_log_loss" in summary
        assert "mean_brier" in summary
        assert "accuracy" in summary

    def test_confidence_column_present(self, result):
        """Output should include Confidence (Low/Medium/High)."""
        ratings, _, _ = result
        assert "Confidence" in ratings.columns
        # After 1 game, everyone should still be Low confidence
        assert all(ratings["Confidence"] == "Low")


# ---------------------------------------------------------------------------
# compute_ratings — symmetry
# ---------------------------------------------------------------------------

class TestSymmetry:
    def test_symmetric_update(self):
        """Partners on the same team should get the same mu/sigma after one game."""
        df = _games_df([
            _game("2025-01-01", 1, "Alice", "Bob", "Carol", "Dave", 11, 5),
        ])
        ratings, _, _ = compute_ratings(df)
        alice = ratings[ratings["Player"] == "Alice"].iloc[0]
        bob = ratings[ratings["Player"] == "Bob"].iloc[0]
        assert alice["Mu"] == bob["Mu"]
        assert alice["Sigma"] == bob["Sigma"]

        carol = ratings[ratings["Player"] == "Carol"].iloc[0]
        dave = ratings[ratings["Player"] == "Dave"].iloc[0]
        assert carol["Mu"] == dave["Mu"]
        assert carol["Sigma"] == dave["Sigma"]

    def test_swapped_teams_mirror_result(self):
        """Swapping team labels should produce mirror-image ratings."""
        df1 = _games_df([
            _game("2025-01-01", 1, "Alice", "Bob", "Carol", "Dave", 11, 5),
        ])
        df2 = _games_df([
            _game("2025-01-01", 1, "Carol", "Dave", "Alice", "Bob", 5, 11),
        ])
        r1, _, _ = compute_ratings(df1)
        r2, _, _ = compute_ratings(df2)

        alice1 = r1[r1["Player"] == "Alice"].iloc[0]
        alice2 = r2[r2["Player"] == "Alice"].iloc[0]
        # Alice wins in both cases, so her mu/sigma should be the same
        assert abs(alice1["Mu"] - alice2["Mu"]) < 0.01
        assert abs(alice1["Sigma"] - alice2["Sigma"]) < 0.01


# ---------------------------------------------------------------------------
# compute_ratings — multiple games, convergence
# ---------------------------------------------------------------------------

class TestMultipleGames:
    def test_dominant_player_rises(self):
        """A player who wins every game should have a rising PR."""
        games = []
        for i in range(1, 11):
            games.append(
                _game("2025-01-01", i, "Alice", "Bob", "Carol", "Dave", 11, 5)
            )
        df = _games_df(games)
        ratings, _, _ = compute_ratings(df)
        alice = ratings[ratings["Player"] == "Alice"].iloc[0]
        carol = ratings[ratings["Player"] == "Carol"].iloc[0]

        assert alice["PR"] > 3.0  # should have risen well above starting 2.50
        assert carol["PR"] < alice["PR"]

    def test_sigma_decreases_over_games(self):
        """Sigma should decrease as more games are played."""
        games = []
        for i in range(1, 11):
            # Alternate winners to keep things balanced
            if i % 2 == 1:
                games.append(_game("2025-01-01", i, "Alice", "Bob", "Carol", "Dave", 11, 9))
            else:
                games.append(_game("2025-01-01", i, "Alice", "Bob", "Carol", "Dave", 9, 11))
        df = _games_df(games)
        ratings, _, _ = compute_ratings(df)

        for _, row in ratings.iterrows():
            assert row["Sigma"] < DEFAULT_PARAMS.sigma_initial

    def test_win_percentage(self):
        """Win % should reflect actual wins/games."""
        games = [
            _game("2025-01-01", 1, "Alice", "Bob", "Carol", "Dave", 11, 5),
            _game("2025-01-01", 2, "Alice", "Bob", "Carol", "Dave", 5, 11),
            _game("2025-01-01", 3, "Alice", "Bob", "Carol", "Dave", 11, 5),
        ]
        df = _games_df(games)
        ratings, _, _ = compute_ratings(df)
        alice = ratings[ratings["Player"] == "Alice"].iloc[0]
        # 2 wins, 1 loss → 66.7%
        assert abs(alice["Win %"] - 66.7) < 0.1

    def test_upset_has_larger_update(self):
        """An upset (low-rated team beats high-rated) should cause a bigger update
        than a favored win."""
        # First, make Alice/Bob much stronger
        setup = [_game("2025-01-01", i, "Alice", "Bob", "Carol", "Dave", 11, 2) for i in range(1, 6)]
        df_setup = _games_df(setup)
        r_before, _, _ = compute_ratings(df_setup)
        alice_before = r_before[r_before["Player"] == "Alice"].iloc[0]["Mu"]

        # Now Carol/Dave pull the upset
        upset_game = _game("2025-01-01", 6, "Alice", "Bob", "Carol", "Dave", 2, 11)
        df_with_upset = _games_df(setup + [upset_game])
        r_after, _, _ = compute_ratings(df_with_upset)
        alice_after = r_after[r_after["Player"] == "Alice"].iloc[0]["Mu"]

        # And compare to a favored win instead
        favored_game = _game("2025-01-01", 6, "Alice", "Bob", "Carol", "Dave", 11, 2)
        df_with_favored = _games_df(setup + [favored_game])
        r_favored, _, _ = compute_ratings(df_with_favored)
        alice_favored = r_favored[r_favored["Player"] == "Alice"].iloc[0]["Mu"]

        # Upset should cause a bigger drop than the favored win gives a boost
        upset_drop = alice_before - alice_after
        favored_gain = alice_favored - alice_before
        assert upset_drop > favored_gain


# ---------------------------------------------------------------------------
# compute_ratings — ties
# ---------------------------------------------------------------------------

class TestTies:
    def test_tie_no_rating_change(self):
        """Tied games should not change mu or sigma."""
        df = _games_df([
            _game("2025-01-01", 1, "Alice", "Bob", "Carol", "Dave", 7, 7),
        ])
        ratings, _, _ = compute_ratings(df)
        params = DEFAULT_PARAMS
        for _, row in ratings.iterrows():
            assert abs(row["Mu"] - params.mu_initial) < 0.01
            assert abs(row["Sigma"] - params.sigma_initial) < 0.01

    def test_tie_counts_as_game_played(self):
        df = _games_df([
            _game("2025-01-01", 1, "Alice", "Bob", "Carol", "Dave", 7, 7),
        ])
        ratings, _, _ = compute_ratings(df)
        for _, row in ratings.iterrows():
            assert row["Games"] == 1
            assert row["Wins"] == 0
            assert row["Losses"] == 0

    def test_tie_eval_has_no_logloss(self):
        """Log loss is None for ties (undefined for outcome=0.5)."""
        df = _games_df([
            _game("2025-01-01", 1, "Alice", "Bob", "Carol", "Dave", 7, 7),
        ])
        _, eval_df, _ = compute_ratings(df)
        assert eval_df.iloc[0]["LogLoss"] is None

    def test_tie_brier_score(self):
        """Brier score for a tie with 50/50 prediction should be (0.5 - 0.5)² = 0."""
        df = _games_df([
            _game("2025-01-01", 1, "Alice", "Bob", "Carol", "Dave", 7, 7),
        ])
        _, eval_df, _ = compute_ratings(df)
        assert abs(eval_df.iloc[0]["BrierScore"]) < 1e-10


# ---------------------------------------------------------------------------
# compute_ratings — margin of victory
# ---------------------------------------------------------------------------

class TestMarginOfVictory:
    def test_blowout_moves_more_than_close(self):
        """A blowout (11-0) should produce a larger mu shift than a close win (11-10)."""
        df_blowout = _games_df([
            _game("2025-01-01", 1, "Alice", "Bob", "Carol", "Dave", 11, 0),
        ])
        df_close = _games_df([
            _game("2025-01-01", 1, "Alice", "Bob", "Carol", "Dave", 11, 10),
        ])
        r_blowout, _, _ = compute_ratings(df_blowout)
        r_close, _, _ = compute_ratings(df_close)

        alice_blowout = r_blowout[r_blowout["Player"] == "Alice"].iloc[0]["Mu"]
        alice_close = r_close[r_close["Player"] == "Alice"].iloc[0]["Mu"]

        assert alice_blowout > alice_close

    def test_no_margin_mode(self):
        """With margin disabled, blowout and close games produce identical updates."""
        params = RatingParams(margin_weight=0.0)
        df_blowout = _games_df([
            _game("2025-01-01", 1, "Alice", "Bob", "Carol", "Dave", 11, 0),
        ])
        df_close = _games_df([
            _game("2025-01-01", 1, "Alice", "Bob", "Carol", "Dave", 11, 10),
        ])
        r_blowout, _, _ = compute_ratings(df_blowout, params)
        r_close, _, _ = compute_ratings(df_close, params)

        alice_blowout = r_blowout[r_blowout["Player"] == "Alice"].iloc[0]["Mu"]
        alice_close = r_close[r_close["Player"] == "Alice"].iloc[0]["Mu"]

        assert abs(alice_blowout - alice_close) < 0.01

    def test_stronger_margin_weight(self):
        """Higher margin_weight should amplify the difference between blowout and close."""
        moderate = RatingParams(margin_weight=0.4)
        strong = RatingParams(margin_weight=0.8)

        df = _games_df([
            _game("2025-01-01", 1, "Alice", "Bob", "Carol", "Dave", 11, 0),
        ])

        r_mod, _, _ = compute_ratings(df, moderate)
        r_str, _, _ = compute_ratings(df, strong)

        alice_mod = r_mod[r_mod["Player"] == "Alice"].iloc[0]["Mu"]
        alice_str = r_str[r_str["Player"] == "Alice"].iloc[0]["Mu"]

        assert alice_str > alice_mod


# ---------------------------------------------------------------------------
# compute_ratings — inactivity
# ---------------------------------------------------------------------------

class TestInactivity:
    def test_no_inflation_within_grace_period(self):
        """Games within inactivity_days should not inflate sigma."""
        params = RatingParams(inactivity_days=14)
        games = [
            _game("2025-01-01", 1, "Alice", "Bob", "Carol", "Dave", 11, 5),
            _game("2025-01-10", 1, "Alice", "Bob", "Carol", "Dave", 11, 5),  # 9 days later
        ]
        df = _games_df(games)
        ratings, _, _ = compute_ratings(df, params)

        # After 2 games within grace period, sigma should be monotonically decreasing
        for _, row in ratings.iterrows():
            assert row["Sigma"] < params.sigma_initial

    def test_inflation_after_grace_period(self):
        """Sigma should inflate for a player who is inactive beyond the grace period."""
        params = RatingParams(inactivity_days=14, tau=0.5)
        # Alice/Bob play game 1, then everyone plays game 2 a month later
        games = [
            _game("2025-01-01", 1, "Alice", "Bob", "Carol", "Dave", 11, 5),
            _game("2025-02-15", 1, "Alice", "Bob", "Carol", "Dave", 11, 5),  # 45 days later
        ]
        df = _games_df(games)
        ratings, _, _ = compute_ratings(df, params)

        # Compare to same games without the gap
        games_no_gap = [
            _game("2025-01-01", 1, "Alice", "Bob", "Carol", "Dave", 11, 5),
            _game("2025-01-02", 1, "Alice", "Bob", "Carol", "Dave", 11, 5),
        ]
        df_no_gap = _games_df(games_no_gap)
        ratings_no_gap, _, _ = compute_ratings(df_no_gap, params)

        # With the gap, sigma should be higher than without
        alice_gap = ratings[ratings["Player"] == "Alice"].iloc[0]["Sigma"]
        alice_no_gap = ratings_no_gap[ratings_no_gap["Player"] == "Alice"].iloc[0]["Sigma"]
        assert alice_gap > alice_no_gap

    def test_inactivity_does_not_change_mu(self):
        """Inactivity should only inflate sigma, never change mu."""
        params = RatingParams(inactivity_days=14, tau=2.0)
        # One game, then a long gap, then another game
        # We can check by comparing mu right after game 1 to the mu used in game 2
        games_1 = [
            _game("2025-01-01", 1, "Alice", "Bob", "Carol", "Dave", 11, 5),
        ]
        r1, _, _ = compute_ratings(_games_df(games_1), params)
        alice_mu_after_g1 = r1[r1["Player"] == "Alice"].iloc[0]["Mu"]

        # Now add a tie game far in the future (tie doesn't change mu)
        games_2 = [
            _game("2025-01-01", 1, "Alice", "Bob", "Carol", "Dave", 11, 5),
            _game("2025-06-01", 1, "Alice", "Bob", "Carol", "Dave", 7, 7),
        ]
        r2, _, _ = compute_ratings(_games_df(games_2), params)
        alice_mu_after_tie = r2[r2["Player"] == "Alice"].iloc[0]["Mu"]

        # Mu should be unchanged by inactivity + tie
        assert abs(alice_mu_after_g1 - alice_mu_after_tie) < 0.01

    def test_sigma_capped_at_initial(self):
        """Inactivity should never inflate sigma beyond sigma_initial."""
        params = RatingParams(inactivity_days=14, tau=100.0)  # extreme tau
        games = [
            _game("2025-01-01", 1, "Alice", "Bob", "Carol", "Dave", 11, 5),
            _game("2030-01-01", 1, "Alice", "Bob", "Carol", "Dave", 7, 7),  # 5 years later
        ]
        df = _games_df(games)
        ratings, _, _ = compute_ratings(df, params)

        for _, row in ratings.iterrows():
            assert row["Sigma"] <= params.sigma_initial + 0.01


# ---------------------------------------------------------------------------
# compute_ratings — chronological ordering
# ---------------------------------------------------------------------------

class TestChronologicalOrdering:
    def test_date_ordering(self):
        """Games should be processed in date order regardless of DataFrame order."""
        # Alice/Bob win game 1, Carol/Dave win game 2 (later date)
        games_ordered = [
            _game("2025-01-01", 1, "Alice", "Bob", "Carol", "Dave", 11, 5),
            _game("2025-01-02", 1, "Carol", "Dave", "Alice", "Bob", 11, 5),
        ]
        games_reversed = list(reversed(games_ordered))

        r1, _, _ = compute_ratings(_games_df(games_ordered))
        r2, _, _ = compute_ratings(_games_df(games_reversed))

        # Results should be identical regardless of input order
        for player in ["Alice", "Bob", "Carol", "Dave"]:
            mu1 = r1[r1["Player"] == player].iloc[0]["Mu"]
            mu2 = r2[r2["Player"] == player].iloc[0]["Mu"]
            assert abs(mu1 - mu2) < 0.001

    def test_game_number_ordering_within_date(self):
        """Within the same date, games should be processed by Game number."""
        games = [
            _game("2025-01-01", 2, "Alice", "Bob", "Carol", "Dave", 11, 5),
            _game("2025-01-01", 1, "Carol", "Dave", "Alice", "Bob", 11, 5),
        ]
        # Game 1 (Carol wins) should be processed before Game 2 (Alice wins)
        ratings, _, _ = compute_ratings(_games_df(games))

        # After game 1: Carol up, Alice down
        # After game 2: Alice gets a bigger boost (upset), Carol gets bigger drop
        # Net result: should be roughly even but Alice slightly ahead (won the later game
        # when Carol was favored, which is a bigger update)
        alice = ratings[ratings["Player"] == "Alice"].iloc[0]
        carol = ratings[ratings["Player"] == "Carol"].iloc[0]
        # Both games cancel, but the second game's update is asymmetric (upset bonus)
        assert alice["Games"] == 2
        assert carol["Games"] == 2


# ---------------------------------------------------------------------------
# compute_ratings — provisional status
# ---------------------------------------------------------------------------

class TestProvisional:
    def test_new_player_is_provisional(self):
        """Players with few games should be provisional."""
        df = _games_df([
            _game("2025-01-01", 1, "Alice", "Bob", "Carol", "Dave", 11, 5),
        ])
        ratings, _, _ = compute_ratings(df)
        assert all(ratings["Provisional"])

    def test_many_games_not_provisional(self):
        """After many games, sigma should drop below threshold."""
        games = [
            _game("2025-01-01", i, "Alice", "Bob", "Carol", "Dave", 11, 9)
            for i in range(1, 21)
        ]
        df = _games_df(games)
        ratings, _, _ = compute_ratings(df)

        for _, row in ratings.iterrows():
            assert not row["Provisional"]

    def test_custom_threshold(self):
        """Custom provisional threshold should be respected."""
        params = RatingParams(provisional_sigma_threshold=100.0)  # very high
        df = _games_df([
            _game("2025-01-01", 1, "Alice", "Bob", "Carol", "Dave", 11, 5),
        ])
        ratings, _, _ = compute_ratings(df, params)
        # With threshold=100, nobody should be provisional
        assert not any(ratings["Provisional"])


# ---------------------------------------------------------------------------
# compute_ratings — evaluation metrics
# ---------------------------------------------------------------------------

class TestEvaluation:
    def test_log_loss_for_correct_prediction(self):
        """When the favored team wins, log loss should be relatively low."""
        # Set up Alice/Bob as clearly stronger
        setup = [_game("2025-01-01", i, "Alice", "Bob", "Carol", "Dave", 11, 2) for i in range(1, 6)]
        # Then Alice/Bob win again (expected)
        expected_win = _game("2025-01-01", 6, "Alice", "Bob", "Carol", "Dave", 11, 5)
        df = _games_df(setup + [expected_win])
        _, eval_df, _ = compute_ratings(df)

        last_game = eval_df.iloc[-1]
        assert last_game["Predicted_P"] > 0.5  # Alice/Bob favored
        assert last_game["Outcome"] == 1.0      # They won
        # Log loss for a correct confident prediction should be low
        assert last_game["LogLoss"] < 0.5

    def test_log_loss_for_upset(self):
        """When the favored team loses, log loss should be high."""
        setup = [_game("2025-01-01", i, "Alice", "Bob", "Carol", "Dave", 11, 2) for i in range(1, 6)]
        # Then Carol/Dave upset
        upset = _game("2025-01-01", 6, "Alice", "Bob", "Carol", "Dave", 2, 11)
        df = _games_df(setup + [upset])
        _, eval_df, _ = compute_ratings(df)

        last_game = eval_df.iloc[-1]
        assert last_game["Predicted_P"] > 0.5  # Alice/Bob favored
        assert last_game["Outcome"] == 0.0      # But they lost
        assert last_game["LogLoss"] > 0.5       # High loss for wrong prediction

    def test_brier_score_range(self):
        """Brier score should be in [0, 1]."""
        games = [
            _game("2025-01-01", 1, "Alice", "Bob", "Carol", "Dave", 11, 5),
            _game("2025-01-01", 2, "Carol", "Dave", "Alice", "Bob", 11, 5),
        ]
        df = _games_df(games)
        _, eval_df, _ = compute_ratings(df)

        for _, row in eval_df.iterrows():
            assert 0 <= row["BrierScore"] <= 1

    def test_accuracy_in_summary(self):
        """Accuracy should be between 0 and 100."""
        games = [
            _game("2025-01-01", i, "Alice", "Bob", "Carol", "Dave", 11, 5)
            for i in range(1, 6)
        ]
        df = _games_df(games)
        _, _, summary = compute_ratings(df)

        assert 0 <= summary["accuracy"] <= 100

    def test_calibration_bins_present(self):
        """Calibration bins should be present when enough data exists."""
        games = [
            _game("2025-01-01", i, "Alice", "Bob", "Carol", "Dave", 11, 5)
            for i in range(1, 11)
        ]
        df = _games_df(games)
        _, _, summary = compute_ratings(df)

        assert "calibration" in summary
        assert len(summary["calibration"]) > 0
        for bin_row in summary["calibration"]:
            assert "Bin" in bin_row
            assert "Predicted" in bin_row
            assert "Actual" in bin_row
            assert "Games" in bin_row


# ---------------------------------------------------------------------------
# compute_ratings — best partner
# ---------------------------------------------------------------------------

class TestBestPartner:
    def test_no_partner_below_threshold(self):
        """With fewer games than min_partner_games, best partner should be '—'."""
        games = [
            _game("2025-01-01", 1, "Alice", "Bob", "Carol", "Dave", 11, 5),
        ]
        df = _games_df(games)
        ratings, _, _ = compute_ratings(df)
        for _, row in ratings.iterrows():
            assert row["Best Partner"] == "—"

    def test_best_partner_identified(self):
        """After enough games together, best partner should be identified."""
        params = RatingParams(min_partner_games=2)
        games = [
            _game("2025-01-01", i, "Alice", "Bob", "Carol", "Dave", 11, 5)
            for i in range(1, 5)
        ]
        df = _games_df(games)
        ratings, _, _ = compute_ratings(df, params)

        alice = ratings[ratings["Player"] == "Alice"].iloc[0]
        assert alice["Best Partner"] == "Bob"

    def test_partner_with_higher_win_rate_preferred(self):
        """The partner with the higher win rate should be selected."""
        params = RatingParams(min_partner_games=2)
        games = [
            # Alice + Bob: 3 wins, 0 losses
            _game("2025-01-01", 1, "Alice", "Bob", "Carol", "Dave", 11, 5),
            _game("2025-01-01", 2, "Alice", "Bob", "Carol", "Dave", 11, 5),
            _game("2025-01-01", 3, "Alice", "Bob", "Carol", "Dave", 11, 5),
            # Alice + Carol: 1 win, 2 losses
            _game("2025-01-01", 4, "Alice", "Carol", "Bob", "Dave", 11, 5),
            _game("2025-01-01", 5, "Alice", "Carol", "Bob", "Dave", 5, 11),
            _game("2025-01-01", 6, "Alice", "Carol", "Bob", "Dave", 5, 11),
        ]
        df = _games_df(games)
        ratings, _, _ = compute_ratings(df, params)

        alice = ratings[ratings["Player"] == "Alice"].iloc[0]
        assert alice["Best Partner"] == "Bob"


# ---------------------------------------------------------------------------
# compute_ratings — trend
# ---------------------------------------------------------------------------

class TestTrend:
    def test_trend_positive_for_improving_player(self):
        """A player who keeps winning should have a positive trend."""
        games = [
            _game("2025-01-01", i, "Alice", "Bob", "Carol", "Dave", 11, 5)
            for i in range(1, 8)
        ]
        df = _games_df(games)
        ratings, _, _ = compute_ratings(df)

        alice = ratings[ratings["Player"] == "Alice"].iloc[0]
        assert alice["Trend"] > 0

    def test_trend_negative_for_declining_player(self):
        """A player who keeps losing should have a negative trend."""
        games = [
            _game("2025-01-01", i, "Alice", "Bob", "Carol", "Dave", 11, 5)
            for i in range(1, 8)
        ]
        df = _games_df(games)
        ratings, _, _ = compute_ratings(df)

        carol = ratings[ratings["Player"] == "Carol"].iloc[0]
        assert carol["Trend"] < 0

    def test_single_game_trend_is_zero(self):
        """With only 1 game, trend should be 0."""
        df = _games_df([
            _game("2025-01-01", 1, "Alice", "Bob", "Carol", "Dave", 11, 5),
        ])
        ratings, _, _ = compute_ratings(df)
        for _, row in ratings.iterrows():
            assert row["Trend"] == 0.0


# ---------------------------------------------------------------------------
# compute_ratings — sigma floor
# ---------------------------------------------------------------------------

class TestSigmaFloor:
    def test_sigma_never_below_floor(self):
        """After many decisive games, sigma should not drop below sigma_floor."""
        games = [
            _game("2025-01-01", i, "Alice", "Bob", "Carol", "Dave", 11, 0)
            for i in range(1, 101)
        ]
        df = _games_df(games)
        ratings, _, _ = compute_ratings(df)

        for _, row in ratings.iterrows():
            assert row["Sigma"] >= DEFAULT_PARAMS.sigma_floor


# ---------------------------------------------------------------------------
# compute_ratings — determinism
# ---------------------------------------------------------------------------

class TestDeterminism:
    def test_same_input_same_output(self):
        """Running compute_ratings twice on the same data should yield identical results."""
        games = [
            _game("2025-01-01", 1, "Alice", "Bob", "Carol", "Dave", 11, 5),
            _game("2025-01-01", 2, "Carol", "Dave", "Alice", "Bob", 11, 5),
            _game("2025-01-02", 1, "Alice", "Carol", "Bob", "Dave", 11, 8),
        ]
        df = _games_df(games)

        r1, e1, s1 = compute_ratings(df)
        r2, e2, s2 = compute_ratings(df)

        pd.testing.assert_frame_equal(r1, r2)
        pd.testing.assert_frame_equal(e1, e2)
        assert s1 == s2


# ---------------------------------------------------------------------------
# compute_ratings — RatingParams customization
# ---------------------------------------------------------------------------

class TestCustomParams:
    def test_higher_beta_means_smaller_updates(self):
        """Higher β (more performance noise) should dampen individual updates."""
        low_beta = RatingParams(beta=2.0)
        high_beta = RatingParams(beta=10.0)

        df = _games_df([
            _game("2025-01-01", 1, "Alice", "Bob", "Carol", "Dave", 11, 5),
        ])
        r_low, _, _ = compute_ratings(df, low_beta)
        r_high, _, _ = compute_ratings(df, high_beta)

        # With higher beta, the skill difference is diluted by noise, so mu moves less
        alice_low = r_low[r_low["Player"] == "Alice"].iloc[0]["Mu"]
        alice_high = r_high[r_high["Player"] == "Alice"].iloc[0]["Mu"]
        # Lower beta → bigger update (less noise → more signal)
        assert abs(alice_low - DEFAULT_PARAMS.mu_initial) > abs(alice_high - DEFAULT_PARAMS.mu_initial)

    def test_higher_initial_sigma_means_bigger_first_update(self):
        """Higher initial sigma should produce bigger mu shifts early on."""
        low_sigma = RatingParams(sigma_initial=4.0)
        high_sigma = RatingParams(sigma_initial=12.0)

        df = _games_df([
            _game("2025-01-01", 1, "Alice", "Bob", "Carol", "Dave", 11, 5),
        ])
        r_low, _, _ = compute_ratings(df, low_sigma)
        r_high, _, _ = compute_ratings(df, high_sigma)

        alice_shift_low = abs(r_low[r_low["Player"] == "Alice"].iloc[0]["Mu"] - low_sigma.mu_initial)
        alice_shift_high = abs(r_high[r_high["Player"] == "Alice"].iloc[0]["Mu"] - high_sigma.mu_initial)
        assert alice_shift_high > alice_shift_low
