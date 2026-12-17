"""Reinforcement-learning building blocks for the local combat stack.

Keep package import light: NumPy-only live inference is used by the portable
app, while Torch modules are imported explicitly by training code.
"""

from wwguide.rl.actions import ACTION_NAMES
from wwguide.rl.features import (LIVE_OBSERVATION_DIM, TransitionRecorder,
                                 encode_game_state)

__all__ = [
    "ACTION_NAMES", "LIVE_OBSERVATION_DIM", "TransitionRecorder",
    "encode_game_state",
]
