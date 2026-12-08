"""Multi-version TAN/NH3/DO schema bridge and derived-feature DAG cycle detector."""

from .contracts import (
    BridgeConfig,
    BridgeTransformResult,
    CycleDetectedError,
    DerivedDagError,
)
from .service import (
    AmmoniaSchemaBridgeService,
    compute_unionized_nh3,
    topological_feature_order,
    weiss_do_saturation_mg_l,
)

__all__ = [
    "AmmoniaSchemaBridgeService",
    "BridgeConfig",
    "BridgeTransformResult",
    "CycleDetectedError",
    "DerivedDagError",
    "compute_unionized_nh3",
    "topological_feature_order",
    "weiss_do_saturation_mg_l",
]
