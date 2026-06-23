from __future__ import annotations

from typing import Any

from soccer_bot.strategies.probability.match_result import MatchResultModel

_MODEL_FACTORIES: dict[str, type[MatchResultModel]] = {
    "match_result": MatchResultModel,
}


def get_probability_model(name: str, **kwargs: Any) -> MatchResultModel:
    factory = _MODEL_FACTORIES.get(name)
    if factory is None:
        raise KeyError(f"unknown probability model: {name}")
    return factory(**kwargs)


def registered_models() -> tuple[str, ...]:
    return tuple(_MODEL_FACTORIES.keys())
