# Algorithmic Trading Bot

**Ejecuta en MetaTrader 5, con gestión de riesgo, las alertas que genera una estrategia en TradingView.**
El puente corre en Python en una instancia **AWS EC2 (Windows Server)**, junto a la terminal de MT5.

[![CI](https://github.com/LeeankFM/Algorithmic-Trading-Bot/actions/workflows/ci.yml/badge.svg)](https://github.com/LeeankFM/Algorithmic-Trading-Bot/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white)
![MQL5](https://img.shields.io/badge/MQL5-MetaTrader%205-1F6FB2)
![AWS](https://img.shields.io/badge/AWS-EC2-FF9900?logo=amazonaws&logoColor=white)

![Flujo](docs/flow-trading-bot.png)

## Cómo funciona

1. **TradingView** (`pine_module/`) dispara una alerta con un JSON: símbolo, lado, riesgo, entrada, stop loss y dos take profit.
2. **El puente en Python** (`python_core/signal_bridge.py`, Flask + waitress en EC2) recibe el webhook y hace cuatro cosas:
   - Comprueba la **clave secreta**.
   - **Valida** la señal: lado BUY o SELL, riesgo máximo, y SL y TP del lado correcto de la entrada.
   - Le asigna un **id único**.
   - La escribe de forma **atómica** en `signal.txt`.
3. **El Expert Advisor** (`mql_modules/experts/FileSignalExecutor.mq5`) lee la señal y abre dos órdenes:
   - Calcula el **lotaje según el % de riesgo** y lo reparte 65/35 entre TP1 y TP2.
   - Al llegar a TP1, **mueve el stop a break-even**.
   - Activa un trailing stop basado en ATR (M15).

| Alerta recibida | Orden ejecutada en MT5 |
|---|---|
| ![Mensaje en Telegram](https://github.com/user-attachments/assets/160d034a-6d3a-4664-9a49-6d2e73298ab3) | ![Orden ejecutada](https://github.com/user-attachments/assets/b67cc68d-a8a5-4b54-85c8-92f1c2c0d7dd) |

## Seguridad del webhook

El webhook es público en internet y puede abrir operaciones reales, así que:

- **Exige una clave** (`WEBHOOK_TOKEN`, mínimo 16 caracteres) y la compara en tiempo constante (`hmac.compare_digest`). TradingView no permite cabeceras propias, así que la clave viaja en el JSON (`"token"`).
- **Rechaza señales peligrosas o mal formadas** con un error 422, sin escribir nada:
  - riesgo por encima de `MAX_RISK_PERCENT` (2 % por defecto);
  - SL o TP del lado equivocado;
  - precios no numéricos;
  - símbolos con caracteres que romperían el formato de la línea.
- **Escribe de forma atómica**: primero en un temporal, luego lo renombra. El EA nunca lee una línea a medias.
- **Un id distinto por señal**: dos alertas idénticas seguidas no se pierden, porque el EA ignora una línea repetida.

## Ejecutar el puente

```powershell
pip install -r requirements.txt
$env:WEBHOOK_TOKEN = "una-clave-larga-y-aleatoria"
$env:SIGNAL_PATH   = "C:\Users\Administrator\AppData\Roaming\MetaQuotes\Terminal\Common\Files\signal.txt"
python python_core/conection.py      # escucha en el puerto 80 (PORT para cambiarlo)
```

En TradingView, escribe la misma clave en el campo **Webhook token** del indicador.

## Tests

```bash
pip install -r requirements-dev.txt
pytest        # 26 tests: autenticación, validación de riesgo, formato de línea y escritura atómica
ruff check .
```

GitHub Actions los ejecuta en Linux y en Windows, porque en producción corre en Windows Server.

> Proyecto personal y educativo. No es una recomendación de inversión.
