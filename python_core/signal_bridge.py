"""Puente TradingView -> MetaTrader 5.

Recibe la alerta JSON de TradingView por webhook, la valida y la deja como una línea en
``signal.txt`` (carpeta Common\\Files de MT5). El Expert Advisor ``FileSignalExecutor.mq5`` lee
ese archivo y abre las órdenes con gestión de riesgo.

Formato de la línea (el que espera el EA): ``id;symbol;side;risk%;entry;sl;tp1;tp2``
"""

from __future__ import annotations

import hmac
import logging
import os
import re
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from flask import Flask, jsonify, request

log = logging.getLogger("signal_bridge")

DEFAULT_SIGNAL_PATH = r"C:\Users\Administrator\AppData\Roaming\MetaQuotes\Terminal\Common\Files\signal.txt"
SYMBOL_RE = re.compile(r"^[A-Za-z0-9._#-]{1,32}$")
SIDES = ("BUY", "SELL")


class SignalError(ValueError):
    """La alerta no cumple el formato o las reglas de riesgo."""


@dataclass(frozen=True)
class Settings:
    token: str
    signal_path: Path
    max_risk_percent: float = 2.0

    @classmethod
    def from_env(cls) -> Settings:
        token = os.environ.get("WEBHOOK_TOKEN", "").strip()
        if len(token) < 16:
            # Sin clave, cualquiera que conozca la URL podría abrir operaciones en la cuenta.
            raise RuntimeError("Define WEBHOOK_TOKEN (mínimo 16 caracteres) antes de arrancar el puente.")
        return cls(
            token=token,
            signal_path=Path(os.environ.get("SIGNAL_PATH", DEFAULT_SIGNAL_PATH)),
            max_risk_percent=float(os.environ.get("MAX_RISK_PERCENT", "2.0")),
        )


@dataclass(frozen=True)
class Signal:
    symbol: str
    side: str
    risk_percent: float
    entry: float
    sl: float
    tp1: float
    tp2: float

    def to_line(self, signal_id: int) -> str:
        values = [self.risk_percent, self.entry, self.sl, self.tp1, self.tp2]
        return ";".join([str(signal_id), self.symbol, self.side, *(f"{v:g}" for v in values)])


def _number(data: dict, key: str) -> float:
    value = data.get(key)
    if isinstance(value, bool) or value is None:
        raise SignalError(f"Falta '{key}' o no es un número")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise SignalError(f"'{key}' debe ser un número, no {value!r}") from None
    if number != number or number in (float("inf"), float("-inf")):
        raise SignalError(f"'{key}' no es un número válido")
    return number


def parse_signal(data: dict, max_risk_percent: float) -> Signal:
    """Valida la alerta: formato, riesgo máximo y que SL/TP estén del lado correcto de la entrada."""
    if not isinstance(data, dict):
        raise SignalError("El cuerpo debe ser un objeto JSON")

    symbol = str(data.get("symbol", "")).strip()
    if not SYMBOL_RE.match(symbol):
        raise SignalError(f"Símbolo no válido: {symbol!r}")

    side = str(data.get("side", "")).strip().upper()
    if side not in SIDES:
        raise SignalError(f"'side' debe ser BUY o SELL, no {data.get('side')!r}")

    risk = _number(data, "risk_percent")
    if not 0 < risk <= max_risk_percent:
        raise SignalError(f"Riesgo {risk}% fuera de rango (0, {max_risk_percent}]")

    entry, sl, tp1, tp2 = (_number(data, k) for k in ("entry", "sl", "tp1", "tp2"))
    if min(entry, sl, tp1, tp2) <= 0:
        raise SignalError("Entrada, SL y TP deben ser precios positivos")

    if side == "BUY" and not (sl < entry < tp1 <= tp2):
        raise SignalError("En BUY se espera SL < entrada < TP1 <= TP2")
    if side == "SELL" and not (sl > entry > tp1 >= tp2):
        raise SignalError("En SELL se espera SL > entrada > TP1 >= TP2")

    return Signal(symbol, side, risk, entry, sl, tp1, tp2)


def write_atomically(path: Path, line: str) -> None:
    """Escribe en un temporal y lo renombra: el EA nunca ve una línea a medio escribir."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".signal-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="ascii", newline="") as f:
            f.write(line)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class SignalIds:
    """Ids crecientes basados en el reloj: dos señales idénticas seguidas no se confunden en el EA."""

    def __init__(self, clock=time.time):
        self._clock = clock
        self._last = 0

    def next(self) -> int:
        self._last = max(self._last + 1, int(self._clock()))
        return self._last


def create_app(settings: Settings, ids: SignalIds | None = None) -> Flask:
    app = Flask(__name__)
    signal_ids = ids or SignalIds()

    @app.get("/health")
    def health():
        return jsonify(status="ok")

    @app.post("/webhook")
    def webhook():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify(error="Se esperaba un JSON"), 400

        # TradingView no permite cabeceras propias: la clave viaja en el cuerpo ("token").
        # También se acepta la cabecera X-Webhook-Token para otros clientes.
        given = str(data.get("token") or request.headers.get("X-Webhook-Token") or "")
        if not hmac.compare_digest(given.encode(), settings.token.encode()):
            log.warning("Webhook rechazado: token inválido desde %s", request.remote_addr)
            return jsonify(error="No autorizado"), 401

        try:
            signal = parse_signal(data, settings.max_risk_percent)
        except SignalError as exc:
            log.warning("Señal rechazada: %s", exc)
            return jsonify(error=str(exc)), 422

        signal_id = signal_ids.next()
        line = signal.to_line(signal_id)
        try:
            write_atomically(settings.signal_path, line)
        except OSError:
            log.exception("No se pudo escribir %s", settings.signal_path)
            return jsonify(error="No se pudo entregar la señal a MetaTrader"), 500

        log.info("Señal %s entregada: %s", signal_id, line)
        return jsonify(status="ok", id=signal_id, line=line), 200

    return app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = Settings.from_env()
    app = create_app(settings)
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "80"))
    log.info("Puente escuchando en %s:%s -> %s", host, port, settings.signal_path)
    from waitress import serve  # servidor de producción (funciona en Windows Server)

    serve(app, host=host, port=port)


if __name__ == "__main__":
    main()
