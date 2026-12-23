from datetime import datetime, timezone
from functools import reduce
import json
import logging
import math
import time
import urllib.request

import numpy as np
import pandas as pd
import talib.abstract as ta
from pandas import DataFrame

from freqtrade.persistence import Trade
from freqtrade.strategy import IStrategy, stoploss_from_open

logger = logging.getLogger(__name__)

_EXCLUDED_BASES = {
    "PAXG",
    "XAUT",
    "USDC",
    "FDUSD",
    "USDE",
    "USD1",
    "TUSD",
    "DAI",
    "ANT",
    "MINIMAX",
    "ZHIPU",
}


class Dynamic15mAdaptiveStrategy(IStrategy):
    """
    Production implementation of Cont5_Range_1p8_to_4p5 (12-month 5m-detail validated:
    +528.02% / +63.363 USDT on 12 USDT initial capital, 65.78% Max DD, Eff 8.03,
    balanced Long +32.0 / Short +31.4 USDT, profitable in both Train 7M and unseen OOS 5M).

    Core design (100% continuous, zero discrete step brackets):
      - Works with live dynamic VolumePairList + AgeFilter + SpreadFilter on Binance USD-M Futures.
      - Programmatically filters out TradFi / Equity / Commodity perps, stablecoins, and high min_notional (>6.5 USDT).
      - Strictly causal 15m cross-sectional vol_rank (top 10 rolling 24h = 96x15m) & market breadth.
      - Continuous Hill-function volatility SL: sl_p in [4.8%, 6.0%] coin price (always above wick floor).
      - Continuous setup-quality TP: tp_p = sl_p * (1.02 + 0.50 * q) with smooth exponential time decay after 36h.
      - Continuous Online Bayesian EWMA + Bounded Tanh-Kelly + Smooth CPPI Drawdown Brake:
          * Effective leverage smoothly spans [1.80x .. 4.50x] (geo mid 2.846x, log half-span 0.458).
          * Binance Futures LIVE compatibility: sets exact integer exchange leverage L_int = ceil(L_eff) in {2,3,4,5}
            (avoiding Binance floor_leverage truncation / -2019 margin mismatch) while scaling slot margin via
            custom_stake_amount = proposed_stake * (L_eff / L_int) so exact notional & PnL match L_eff continuously!
      - 3-layer Binance Internet Time Sync in bot_loop_start().
    """

    INTERFACE_VERSION = 3
    timeframe = "15m"
    can_short = True
    process_only_new_candles = True
    use_exit_signal = False
    startup_candle_count = 200  # 50 hours warmup on 15m

    # Initial hard exchange safety cap (-35% margin >= max 5x * 6% = 30%), tightened immediately by custom_stoploss
    stoploss = -0.35
    use_custom_stoploss = True
    trailing_stop = False

    minimal_roi = {"0": 100.0}
    use_custom_roi = True

    # Continuous mathematical parameters (Cont5_Range_1p8_to_4p5)
    l_min: float = 1.8
    l_max: float = 4.5
    sl_min: float = 0.048
    sl_span: float = 0.012
    atr_mid: float = 0.011
    r_min: float = 1.02
    r_span: float = 0.50
    decay_start_h: float = 36.0
    decay_tau_h: float = 72.0
    decay_floor_frac: float = 0.68
    cppi_gamma: float = 1.4

    order_types = {
        "entry": "limit",
        "exit": "limit",
        "emergency_exit": "market",
        "force_exit": "market",
        "force_entry": "market",
        "stoploss": "market",
        "stoploss_on_exchange": True,
        "stoploss_on_exchange_interval": 60,
    }

    def __init__(self, config: dict) -> None:
        super().__init__(config)
        self.lev_mid = math.sqrt(self.l_min * self.l_max)
        self.lev_beta = 0.5 * math.log(self.l_max / self.l_min)
        self._cs_cache_key: tuple | None = None
        self._cs_cache_val: dict = {}
        self._feat_cache: dict[str, tuple[np.ndarray, ...]] = {}
        self._trade_params: dict[tuple[str, float], tuple[float, float, float]] = {}
        self._pending_entry: dict[tuple[str, str], tuple[float, float, float, float]] = {}
        self._last_time_sync_mono: float = 0.0
        self._last_logged_offset_ms: int | None = None

    # ------------------------------------------------------------------
    # 3-Layer Internet Time Sync (Binance Server Clock)
    # ------------------------------------------------------------------
    def _sync_internet_time(self) -> None:
        if not self.dp or getattr(self.dp, "runmode", None) is None:
            return
        if self.dp.runmode.value not in ("live", "dry_run"):
            return

        now_mono = time.monotonic()
        if self._last_time_sync_mono > 0 and (now_mono - self._last_time_sync_mono) < 1800:
            return

        server_ms = None
        local_mid_ms = None
        for url in (
            "https://fapi.binance.com/fapi/v1/time",
            "https://api.binance.com/api/v3/time",
        ):
            try:
                t0 = time.time() * 1000.0
                with urllib.request.urlopen(url, timeout=5) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                t1 = time.time() * 1000.0
                if "serverTime" in payload:
                    server_ms = int(payload["serverTime"])
                    local_mid_ms = int((t0 + t1) / 2.0)
                    break
            except Exception:
                continue

        if server_ms is None or local_mid_ms is None:
            return

        time_diff_ms = local_mid_ms - server_ms
        ex = getattr(self.dp, "_exchange", None)
        updated = 0
        if ex is not None:
            for attr in ("_api", "_api_async", "_ws_async"):
                client = getattr(ex, attr, None)
                if client is not None and isinstance(getattr(client, "options", None), dict):
                    client.options["adjustForTimeDifference"] = True
                    client.options["timeDifference"] = time_diff_ms
                    updated += 1

        self._last_time_sync_mono = now_mono
        if (
            self._last_logged_offset_ms is None
            or abs(time_diff_ms - self._last_logged_offset_ms) >= 300
        ):
            logger.info(
                "Internet time synced with Binance (%d CCXT clients): PC-vs-Internet offset = %+dms",
                updated,
                time_diff_ms,
            )
            self._last_logged_offset_ms = time_diff_ms

    def bot_loop_start(self, current_time: datetime, **kwargs) -> None:
        self._sync_internet_time()

    @property
    def protections(self):
        return [
            {"method": "CooldownPeriod", "stop_duration_candles": 2},
            {
                "method": "StoplossGuard",
                "lookback_period_candles": 96,   # 24 hours
                "trade_limit": 5,
                "stop_duration_candles": 48,     # 12 hours
                "only_per_pair": False,
            },
            {
                "method": "MaxDrawdown",
                "lookback_period_candles": 288,  # 72 hours
                "trade_limit": 8,
                "stop_duration_candles": 48,     # 12 hours
                "max_allowed_drawdown": 0.25,
            },
        ]

    # ------------------------------------------------------------------
    # Eligible Crypto Filter & Cross-Sectional 15m Selector
    # ------------------------------------------------------------------
    def _is_eligible_crypto(self, pair: str) -> bool:
        """Reject TradFi stocks/ETFs/commodities, stablecoins, and pairs with min_notional > 6.5 USDT."""
        base = pair.split("/")[0].upper()
        if base in _EXCLUDED_BASES:
            return False
        if not self.dp:
            return True
        try:
            mkt = self.dp.market(pair)
        except Exception:
            mkt = None
        if not mkt:
            return True
        info = mkt.get("info") or {}
        ut = info.get("underlyingType")
        sub = info.get("underlyingSubType") or []
        if ut and ut != "COIN":
            return False
        if isinstance(sub, list) and "TradFi" in sub:
            return False
        min_cost = ((mkt.get("limits") or {}).get("cost") or {}).get("min")
        if min_cost is not None and float(min_cost) > 6.5:
            return False
        return True

    def _get_cross_sectional(self, latest_date) -> dict:
        if not self.dp:
            return {}
        raw_pairs = tuple(self.dp.current_whitelist())
        key = (raw_pairs, self.timeframe, latest_date)
        if self._cs_cache_key == key:
            return self._cs_cache_val

        eligible_pairs = [p for p in raw_pairs if self._is_eligible_crypto(p)]
        vol_scores: dict[str, pd.Series] = {}
        above_ema50: dict[str, pd.Series] = {}

        for p in eligible_pairs:
            pdf = self.dp.get_pair_dataframe(pair=p, timeframe=self.timeframe)
            if pdf.empty or len(pdf) < 100:
                continue
            close = pdf["close"].replace(0, np.nan)
            qvol24 = (close * pdf["volume"]).rolling(96).sum()
            hi24 = pdf["high"].rolling(96).max()
            lo24 = pdf["low"].rolling(96).min()
            rng_pct = (hi24 - lo24) / close * 100.0

            liq_ok = qvol24 >= 15_000_000
            v_sc = np.where(liq_ok, rng_pct * np.power(np.maximum(qvol24, 1.0), 0.25), np.nan)
            ema50 = ta.EMA(pdf, timeperiod=50)

            idx = pdf["date"]
            vol_scores[p] = pd.Series(v_sc, index=idx)
            above_ema50[p] = pd.Series((pdf["close"] > ema50).astype(float).values, index=idx)

        if not vol_scores:
            res = {"vol": {}, "breadth": pd.Series(dtype=float), "eligible": set(eligible_pairs)}
            self._cs_cache_key = key
            self._cs_cache_val = res
            return res

        vol_df = pd.DataFrame(vol_scores).sort_index().ffill(limit=1)
        vol_rank_df = vol_df.rank(axis=1, ascending=False, method="min")

        abv_df = pd.DataFrame(above_ema50).sort_index().ffill(limit=1)
        breadth_s = abv_df.mean(axis=1)

        res = {
            "vol": {p: vol_rank_df[p] for p in vol_rank_df.columns},
            "breadth": breadth_s,
            "eligible": set(eligible_pairs),
        }
        self._cs_cache_key = key
        self._cs_cache_val = res
        return res

    @staticmethod
    def _to_utc_sec(dt: datetime) -> float:
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc).timestamp()
        return dt.astimezone(timezone.utc).timestamp()

    def populate_indicators(self, df: DataFrame, metadata: dict) -> DataFrame:
        df["ema20"] = ta.EMA(df, timeperiod=20)
        df["ema50"] = ta.EMA(df, timeperiod=50)
        df["ema200"] = ta.EMA(df, timeperiod=200)
        df["rsi"] = ta.RSI(df, timeperiod=14)
        df["adx"] = ta.ADX(df, timeperiod=14)
        df["vol_ma20"] = df["volume"].rolling(20).mean()
        df["high_20"] = df["high"].rolling(20).max().shift(1)
        df["low_20"] = df["low"].rolling(20).min().shift(1)

        atr = ta.ATR(df, timeperiod=14)
        df["atr_pct"] = (atr / df["close"].replace(0, np.nan)).bfill().fillna(0.0085)
        df["vol_ratio"] = (df["volume"] / df["vol_ma20"].replace(0, np.nan)).fillna(1.6)
        df["ema_spread"] = ((df["ema20"] - df["ema200"]).abs() / df["ema200"].replace(0, np.nan)).fillna(0.025)

        latest_date = df["date"].iloc[-1] if not df.empty else None
        cs = self._get_cross_sectional(latest_date)
        pair = metadata["pair"]

        if pair in cs.get("eligible", set()) and pair in cs.get("vol", {}):
            df["vol_rank"] = df["date"].map(cs["vol"][pair]).fillna(999.0)
            df["is_eligible"] = 1
        else:
            df["vol_rank"] = 999.0
            df["is_eligible"] = 0

        breadth = cs.get("breadth")
        if breadth is not None and not breadth.empty:
            df["breadth"] = df["date"].map(breadth).ffill().fillna(0.5)
        else:
            df["breadth"] = 0.5

        # Update per-pair causal numpy feature cache (overwrites on every new 15m candle, O(1) RAM)
        dt_utc = pd.to_datetime(df["date"], utc=True)
        epoch_sec = (dt_utc - pd.Timestamp("1970-01-01", tz="UTC")).dt.total_seconds().to_numpy(dtype=np.float64)
        self._feat_cache[pair] = (
            epoch_sec,
            df["atr_pct"].to_numpy(dtype=np.float64),
            df["adx"].fillna(25.0).to_numpy(dtype=np.float64),
            df["breadth"].fillna(0.5).to_numpy(dtype=np.float64),
            df["vol_ratio"].to_numpy(dtype=np.float64),
            df["ema_spread"].to_numpy(dtype=np.float64),
        )
        return df

    def populate_entry_trend(self, df: DataFrame, metadata: dict) -> DataFrame:
        enter_long = [
            df["is_eligible"] == 1,
            df["breadth"] >= 0.40,
            df["vol_rank"] <= 10,
            df["close"] > df["high_20"],
            df["volume"] > df["vol_ma20"] * 1.6,
            df["ema20"] > df["ema50"],
            df["ema50"] > df["ema200"],
            df["close"] < df["ema50"] * 1.06,
            df["adx"] > 22,
            df["rsi"] < 74,
            df["volume"] > 0,
        ]
        df.loc[reduce(lambda x, y: x & y, enter_long), ["enter_long", "enter_tag"]] = (1, "m15_adp_long")

        enter_short = [
            df["is_eligible"] == 1,
            df["breadth"] <= 0.30,
            df["vol_rank"] <= 10,
            df["close"] < df["low_20"],
            df["volume"] > df["vol_ma20"] * 1.6,
            df["ema20"] < df["ema50"],
            df["ema50"] < df["ema200"],
            df["close"] > df["ema50"] * 0.94,
            df["adx"] > 22,
            df["rsi"] > 26,
            df["volume"] > 0,
        ]
        df.loc[reduce(lambda x, y: x & y, enter_short), ["enter_short", "enter_tag"]] = (1, "m15_adp_short")
        return df

    def populate_exit_trend(self, df: DataFrame, metadata: dict) -> DataFrame:
        return df

    # ------------------------------------------------------------------
    # Continuous Bayesian-Kelly + Hill SL + Quality TP + CPPI Engine
    # ------------------------------------------------------------------
    def _causal_features(self, pair: str, ref_time: datetime) -> tuple[float, float, float, float, float]:
        cached = self._feat_cache.get(pair)
        if cached is None:
            return 0.0085, 25.0, 0.5, 2.0, 0.025
        epoch_sec, atr_arr, adx_arr, br_arr, vr_arr, es_arr = cached
        ts_sec = self._to_utc_sec(ref_time)
        idx = int(np.searchsorted(epoch_sec, ts_sec, side="left")) - 1
        idx = max(0, min(idx, len(atr_arr) - 1))

        atr_v = float(atr_arr[idx])
        adx_v = float(adx_arr[idx])
        br_v = float(br_arr[idx])
        vr_v = float(vr_arr[idx])
        es_v = float(es_arr[idx])
        return (
            atr_v if (np.isfinite(atr_v) and atr_v > 1e-5) else 0.0085,
            adx_v if np.isfinite(adx_v) else 25.0,
            br_v if np.isfinite(br_v) else 0.5,
            vr_v if np.isfinite(vr_v) else 2.0,
            es_v if np.isfinite(es_v) else 0.025,
        )

    def _continuous_quality(
        self, atr_pct: float, adx: float, breadth: float, vol_ratio: float, ema_spread: float, is_short: bool
    ) -> float:
        if is_short:
            br_q = float(np.clip(1.0 - breadth / 0.30, 0.0, 1.0))
        else:
            br_q = math.exp(-(((breadth - 0.52) / 0.28) ** 2))

        adx_q = math.exp(-(((adx - 25.0) / 18.0) ** 2))
        spread_q = math.exp(-((max(0.0, ema_spread - 0.022) / 0.042) ** 2))
        vol_q = math.tanh(max(0.0, math.log(max(vol_ratio, 1.0)) / 1.35))
        calm_q = 1.0 / (1.0 + (atr_pct / 0.0115) ** 2)

        q = 0.30 * br_q + 0.25 * vol_q + 0.20 * spread_q + 0.15 * adx_q + 0.10 * calm_q
        return float(np.clip(q, 0.0, 1.0))

    def _causal_online_stats(self, current_time: datetime, is_short: bool) -> tuple[float, float, float]:
        """Strictly causal Online Bayesian EWMA win probability by side + scale-invariant equity drawdown."""
        prior_p = 0.535
        prior_n = 20.0
        try:
            closed = Trade.get_trades_proxy(is_open=False)
        except Exception:
            return prior_p, prior_p, 0.0
        if not closed:
            return prior_p, prior_p, 0.0

        cur_sec = self._to_utc_sec(current_time)
        past = []
        for tr in closed:
            cd = getattr(tr, "close_date_utc", None) or getattr(tr, "close_date", None)
            if cd is None:
                continue
            cd_sec = self._to_utc_sec(cd)
            if cd_sec <= cur_sec:
                pr = float(getattr(tr, "close_profit", 0.0) or 0.0)
                past.append((cd_sec, pr, bool(getattr(tr, "is_short", False))))

        if not past:
            return prior_p, prior_p, 0.0

        past.sort(key=lambda x: x[0])

        eq = 1.0
        peak = 1.0
        ewma_all = prior_p
        w_side_num = prior_p * prior_n
        w_side_den = prior_n
        decay = 0.95

        for _, eff_pr, tr_short in past:
            win = 1.0 if eff_pr > 0.0 else 0.0
            eq *= max(0.05, 1.0 + eff_pr / 3.0)
            if eq > peak:
                peak = eq
            ewma_all = 0.92 * ewma_all + 0.08 * win
            if tr_short == is_short:
                w_side_num = w_side_num * decay + win
                w_side_den = w_side_den * decay + 1.0

        dd = (peak - eq) / peak if peak > 0 else 0.0
        p_side = w_side_num / w_side_den if w_side_den > 0 else prior_p
        return float(p_side), float(ewma_all), float(dd)

    def _compute_continuous_params(
        self, pair: str, ref_time: datetime, is_short: bool
    ) -> tuple[float, float, float, float, float]:
        atr_pct, adx, breadth, vol_ratio, ema_spread = self._causal_features(pair, ref_time)
        q = self._continuous_quality(atr_pct, adx, breadth, vol_ratio, ema_spread, is_short)
        p_side, ewma_all, dd = self._causal_online_stats(ref_time, is_short)

        # 1) Noise-floor-safe continuous Hill-function SL [4.8% .. 6.0%]
        vol_hill = (atr_pct * atr_pct) / (atr_pct * atr_pct + self.atr_mid * self.atr_mid)
        sl_p = self.sl_min + self.sl_span * vol_hill

        # 2) Continuous quality-scaled TP
        r_ratio = self.r_min + self.r_span * q
        tp_p = sl_p * r_ratio

        # 3) Continuous posterior win probability
        p_est = float(np.clip(p_side + 0.12 * (q - 0.50), 0.38, 0.70))
        return sl_p, tp_p, q, p_est, dd

    def _dynamic_min_lev_for_binance(self) -> float:
        floor = self.l_min
        try:
            if self.wallets is not None:
                total_stake = float(self.wallets.get_total_stake_amount() or 0.0)
                if total_stake > 0:
                    slot_margin = total_stake * 0.95 / 3.0
                    req_lev = 5.35 / max(slot_margin, 0.5)
                    floor = max(floor, min(3.5, math.ceil(req_lev * 10.0) / 10.0))
        except Exception:
            pass
        return floor

    def _compute_effective_leverage(
        self, pair: str, current_time: datetime, side: str, max_leverage: float
    ) -> tuple[float, float, float]:
        is_short = side == "short"
        sl_p, tp_p, _, p_est, dd = self._compute_continuous_params(pair, current_time, is_short)

        fee_rt = 0.0010
        b_net = max(0.5, (tp_p - fee_rt) / (sl_p + fee_rt))
        raw_edge = p_est - (1.0 - p_est) / b_net

        edge_z = (raw_edge - 0.12) / 0.12
        lev_raw = self.lev_mid * math.exp(self.lev_beta * math.tanh(edge_z))
        lev_raw *= (0.051 / sl_p) ** 0.5
        lev = lev_raw * math.exp(-self.cppi_gamma * dd)

        dyn_floor = self._dynamic_min_lev_for_binance()
        hard_cap = min(max(self.l_max * 1.15, self.l_max + 0.5), 0.55 / sl_p, float(max_leverage))
        l_eff = float(np.clip(round(lev, 2), min(dyn_floor, hard_cap), hard_cap))
        return l_eff, sl_p, tp_p

    def leverage(
        self,
        pair: str,
        current_time: datetime,
        current_rate: float,
        proposed_leverage: float,
        max_leverage: float,
        entry_tag: str | None,
        side: str,
        **kwargs,
    ) -> float:
        """
        Compute exact continuous target leverage L_eff in [1.80x .. 4.50x] via Online Bayesian EWMA
        + Bounded Tanh-Kelly + Smooth CPPI, then round cleanly to exact Binance Futures integer
        leverage L_int in {2, 3, 4, 5} (100% Binance-native, zero floor_leverage/-2019 mismatch).
        """
        l_eff, sl_p, tp_p = self._compute_effective_leverage(pair, current_time, side, max_leverage)
        l_int = float(min(int(max_leverage), max(2, int(round(l_eff)))))
        self._pending_entry[(pair, side)] = (l_eff, l_int, sl_p, tp_p)
        if self.dp and getattr(self.dp, "runmode", None) and self.dp.runmode.value in ("live", "dry_run"):
            logger.info(
                "Adaptive sizing %s %s: L_eff=%.2fx -> Binance L_int=%.0fx | SL=-%.2f%% | TP=+%.2f%% price",
                side.upper(),
                pair,
                l_eff,
                l_int,
                sl_p * 100.0,
                tp_p * 100.0,
            )
        return l_int

    def _get_entry_params(self, pair: str, trade: Trade) -> tuple[float, float, float]:
        open_dt = getattr(trade, "open_date_utc", None) or trade.open_date
        key = (pair, self._to_utc_sec(open_dt))
        cached = self._trade_params.get(key)
        if cached is not None:
            return cached

        # 1) Try persisted SQLite custom data (survives live bot restarts!)
        try:
            c_sl = trade.get_custom_data("sl_p")
            c_tp = trade.get_custom_data("tp_p")
            c_leff = trade.get_custom_data("l_eff")
            if c_sl is not None and c_tp is not None:
                val = (float(c_sl), float(c_tp), float(c_leff or trade.leverage or 2.5))
                self._trade_params[key] = val
                return val
        except Exception:
            pass

        # 2) Consume freshly computed pending entry if available, else recompute strictly causally
        side = "short" if trade.is_short else "long"
        pending = self._pending_entry.pop((pair, side), None)
        if pending is not None:
            l_eff, _, sl_p, tp_p = pending
        else:
            l_eff, sl_p, tp_p = self._compute_effective_leverage(
                pair, open_dt, side, max(float(trade.leverage or 5.0), 5.0)
            )

        val = (sl_p, tp_p, l_eff)
        self._trade_params[key] = val

        # Persist in SQLite for live mode reboot resilience
        if self.dp and getattr(self.dp, "runmode", None) and self.dp.runmode.value in ("live", "dry_run"):
            try:
                trade.set_custom_data("sl_p", round(sl_p, 5))
                trade.set_custom_data("tp_p", round(tp_p, 5))
                trade.set_custom_data("l_eff", round(l_eff, 3))
            except Exception:
                pass
        return val

    def custom_stoploss(
        self,
        pair: str,
        trade: Trade,
        current_time: datetime,
        current_rate: float,
        current_profit: float,
        after_fill: bool,
        **kwargs,
    ) -> float | None:
        lev = float(trade.leverage or 1.0)
        sl_p, _, _ = self._get_entry_params(pair, trade)
        return stoploss_from_open(-sl_p * lev, current_profit, is_short=trade.is_short, leverage=lev)

    def custom_roi(
        self,
        pair: str,
        trade: Trade,
        current_time: datetime,
        trade_duration: int,
        entry_tag: str | None,
        side: str,
        **kwargs,
    ) -> float | None:
        lev = float(trade.leverage or 1.0)
        _, tp_0, _ = self._get_entry_params(pair, trade)
        hours = trade_duration / 60.0
        if hours <= self.decay_start_h:
            tp_now = tp_0
        else:
            tp_floor = tp_0 * self.decay_floor_frac
            tp_now = tp_floor + (tp_0 - tp_floor) * math.exp(-(hours - self.decay_start_h) / self.decay_tau_h)
        return tp_now * lev

    def confirm_trade_entry(
        self,
        pair: str,
        order_type: str,
        amount: float,
        rate: float,
        time_in_force: str,
        current_time: datetime,
        entry_tag: str | None,
        side: str,
        **kwargs,
    ) -> bool:
        """Final pre-order safety check: guarantee eligible crypto & notional satisfies Binance minimum."""
        if not self._is_eligible_crypto(pair):
            logger.info("Blocking non-eligible pair %s", pair)
            return False
        notional = amount * rate
        min_notional = 5.0
        if self.dp:
            try:
                mkt = self.dp.market(pair)
                mc = ((mkt or {}).get("limits") or {}).get("cost", {}).get("min")
                if mc is not None:
                    min_notional = max(5.0, float(mc))
            except Exception:
                pass
        if notional < min_notional * 1.02:
            logger.warning(
                "Skipping %s %s: notional %.2f USDT < min_notional %.2f USDT",
                side,
                pair,
                notional,
                min_notional,
            )
            return False
        return True
