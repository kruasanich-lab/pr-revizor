"""Cursor SDK model catalogue."""

from __future__ import annotations

import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from cursor_sdk import Bridge, Client


@dataclass(frozen=True)
class ModelInfo:
    id: str
    parameters: Mapping[str, tuple[str, ...]]
    """Parameter name to allowed values, for example ``reasoning``: ``low``, ``high``."""
    variants: Sequence[Mapping[str, str]]
    """Parameter combinations the model accepts."""

    def check_params(self, params: Mapping[str, str]) -> str | None:
        """Return why ``params`` are not accepted by the model, or ``None``."""
        for name, value in params.items():
            if name not in self.parameters:
                return f"'{self.id}' has no parameter '{name}'; parameters: {self.describe_parameters()}"
            if value not in self.parameters[name]:
                return f"'{name}' of '{self.id}' must be one of {'|'.join(self.parameters[name])}, got '{value}'"
        if self.variants and not any(
            all(variant.get(name) == value for name, value in params.items()) for variant in self.variants
        ):
            return f"'{self.id}' has no variant with {format_params(params)}"
        return None

    def describe_parameters(self) -> str:
        return ", ".join(f"{name}={'|'.join(values)}" for name, values in self.parameters.items()) or "none"


def format_params(params: Mapping[str, str]) -> str:
    return ",".join(f"{name}={value}" for name, value in params.items())


def list_models(api_key: str, timeout: float) -> list[ModelInfo]:
    """Return the models available to ``api_key``.

    The SDK bridge starts in an empty temporary workspace, so it cannot pick up files or rules
    from the working directory.
    """
    with (
        tempfile.TemporaryDirectory(prefix="pr-reviewer-") as workspace,
        Bridge.launch(workspace=workspace) as bridge,
        Client(bridge.endpoint, timeout=timeout) as client,
    ):
        models = client.list_models(api_key=api_key)
    return sorted(
        (
            ModelInfo(
                id=model.id,
                parameters={
                    parameter.id: tuple(value.value for value in parameter.values) for parameter in model.parameters
                },
                variants=[{param.id: param.value for param in variant.params} for variant in model.variants],
            )
            for model in models
        ),
        key=lambda model: model.id,
    )
