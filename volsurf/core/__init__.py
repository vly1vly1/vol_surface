"""Quant core: pricing & Greeks (black), smile fitting & arbitrage (svi),
parity forwards (forward), across-expiry interpolation (interp).

Pure functions, numpy/scipy only. Units are documented in each module
(DESIGN.md §4 is the contract).
"""

from . import black, forward, interp, svi
from .black import (black76, d1_d2, greeks, implied_vol, implied_vol_black76, implied_vol_vec,
                    inverse_delta, price, strike_from_delta)
from .forward import implied_forward
from .interp import (constant_maturity, constant_maturity_delta, constant_maturity_vol, delta_to_k,
                     k_to_delta, market_pillars, market_vol_at_delta, total_variance_interp)
from .svi import (SVIParams, butterfly_check, calendar_check, density_from_svi, fit_svi,
                  g_function, market_atm, svi_iv, svi_w)

__all__ = [
    "black", "forward", "interp", "svi",
    "black76", "d1_d2", "greeks", "implied_vol", "implied_vol_black76", "implied_vol_vec",
    "inverse_delta", "price", "strike_from_delta", "implied_forward",
    "constant_maturity", "constant_maturity_delta", "delta_to_k", "k_to_delta",
    "total_variance_interp", "SVIParams", "butterfly_check", "calendar_check",
    "density_from_svi", "fit_svi", "g_function", "svi_iv", "svi_w",
    "market_atm", "market_vol_at_delta", "market_pillars", "constant_maturity_vol",
]
