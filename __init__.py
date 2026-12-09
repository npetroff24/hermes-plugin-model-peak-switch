"""model-peak-switch v3 — follow the model Hermes actually uses.

The ``llm_request`` middleware sends the outgoing request to the configured backup model during
that model's peak windows. The source of truth is the request context, not plugin settings;
delegates are skipped. Nothing is written to ``config.yaml``; ``agent.model`` and ``delegation.*``
are never touched.
"""

from __future__ import annotations

import logging

from . import peak_switch

logger = logging.getLogger(__name__)


def register(ctx) -> None:
    peak_switch.init(ctx)
    ctx.register_middleware("llm_request", peak_switch.on_llm_request)
    ctx.register_command(
        "peak",
        handler=peak_switch.handle_command,
        description="Provider peak windows: switch the main model inside the request, status, check.",
        args_hint="[status|all|check|windows|on|off]",
    )
    # Keep the cached provider catalog at most a day old without touching the request hot path.
    # Registering a daemon thread costs nothing here (it sleeps first) and dies with the process.
    peak_switch.start_refresher()
    logger.debug("model-peak-switch registered (llm_request middleware, daily catalog refresh)")
