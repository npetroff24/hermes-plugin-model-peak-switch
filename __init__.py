"""model-peak-switch — держит основную модель на дешёвом слоте в пиковые окна провайдера.

Middleware ``llm_request`` подменяет ``model`` в исходящем запросе. Ничего не пишется в
``config.yaml``, агент и делегат не трогаются.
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
        description="Пиковые окна провайдера: переключение основной модели в запросе, статус, проверка.",
        args_hint="[status|all|check|windows|on|off]",
    )
    logger.debug("model-peak-switch registered (llm_request middleware)")
