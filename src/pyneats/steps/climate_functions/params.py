"""
Climate Functions Parameters Module

Defines the dataclass for parameters used by climate function steps.
"""

from __future__ import annotations

from dataclasses import dataclass

from pyneats.core.steps import BaseParams


__all__ = ["ClimateParams"]


@dataclass(frozen=True)
class ClimateParams(BaseParams):
    """
    Parameters for climate function steps.

    Extend this class to define specific parameters for climate function models.
    The non-CO2 scaling is not a parameter of these steps: they write the model
    output as it is and the GWP step applies the scaling factor.
    """
