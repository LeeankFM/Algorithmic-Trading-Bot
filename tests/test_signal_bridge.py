import pytest

from signal_bridge import Settings, SignalError, SignalIds, create_app, parse_signal, write_atomically

TOKEN = "s3cret-token-for-tests"
BUY = {"symbol": "BTCUSD.sa", "side": "buy", "risk_percent": 1, "entry": 100, "sl": 95, "tp1": 110, "tp2": 120}
SELL = {"symbol": "ETHUSD.sa", "side": "SELL", "risk_percent": 0.5, "entry": 100, "sl": 105, "tp1": 90, "tp2": 80}


@pytest.fixture
def signal_file(tmp_path):
    return tmp_path / "Common" / "Files" / "signal.txt"


@pytest.fixture
def client(signal_file):
    clock = iter([1_700_000_000, 1_700_000_000, 1_700_000_005])
    app = create_app(Settings(token=TOKEN, signal_path=signal_file), SignalIds(clock=lambda: next(clock)))
    return app.test_client()


def post(client, body):
    return client.post("/webhook", json=body)


# --- autenticación -------------------------------------------------------------------------

def test_rejects_requests_without_token(client, signal_file):
    response = post(client, BUY)
    assert response.status_code == 401
    assert not signal_file.exists()


def test_rejects_wrong_token(client, signal_file):
    assert post(client, {**BUY, "token": "otro-token-cualquiera"}).status_code == 401
    assert not signal_file.exists()


def test_accepts_token_in_header_for_other_clients(client):
    response = client.post("/webhook", json=BUY, headers={"X-Webhook-Token": TOKEN})
    assert response.status_code == 200


def test_settings_require_a_long_token(monkeypatch):
    monkeypatch.setenv("WEBHOOK_TOKEN", "corto")
    with pytest.raises(RuntimeError):
        Settings.from_env()
    monkeypatch.setenv("WEBHOOK_TOKEN", TOKEN)
    monkeypatch.setenv("MAX_RISK_PERCENT", "1.5")
    assert Settings.from_env().max_risk_percent == 1.5


# --- entrega a MetaTrader -----------------------------------------------------------------

def test_valid_signal_is_written_in_the_format_the_ea_expects(client, signal_file):
    response = post(client, {**BUY, "token": TOKEN})
    assert response.status_code == 200
    assert signal_file.read_text() == "1700000000;BTCUSD.sa;BUY;1;100;95;110;120"
    assert response.get_json()["id"] == 1700000000


def test_identical_signals_get_different_ids(client, signal_file):
    first = post(client, {**BUY, "token": TOKEN}).get_json()["id"]
    second = post(client, {**BUY, "token": TOKEN}).get_json()["id"]
    assert second > first, "el EA ignora una línea idéntica a la anterior"


def test_non_json_body_is_rejected(client):
    response = client.post("/webhook", data="hola", content_type="text/plain")
    assert response.status_code == 400


def test_write_failure_returns_500(client, signal_file, monkeypatch):
    def boom(*_):
        raise OSError("disco lleno")

    monkeypatch.setattr("signal_bridge.write_atomically", boom)
    assert post(client, {**BUY, "token": TOKEN}).status_code == 500


def test_health(client):
    assert client.get("/health").get_json() == {"status": "ok"}


def test_write_atomically_replaces_previous_signal(tmp_path):
    target = tmp_path / "signal.txt"
    write_atomically(target, "1;A;BUY;1;1;1;1;1")
    write_atomically(target, "2;B;SELL;1;1;1;1;1")
    assert target.read_text() == "2;B;SELL;1;1;1;1;1"
    assert [p.name for p in tmp_path.iterdir()] == ["signal.txt"], "no deben quedar temporales"


# --- validación de la señal ---------------------------------------------------------------

def test_parses_sell_signal():
    signal = parse_signal(SELL, max_risk_percent=2)
    assert signal.side == "SELL"
    assert signal.to_line(7) == "7;ETHUSD.sa;SELL;0.5;100;105;90;80"


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"side": "HOLD"}, "BUY o SELL"),
        ({"symbol": ""}, "Símbolo"),
        ({"symbol": "BTC;USD"}, "Símbolo"),  # el ; rompería el formato de la línea
        ({"risk_percent": 0}, "Riesgo"),
        ({"risk_percent": 5}, "Riesgo"),
        ({"risk_percent": "mucho"}, "número"),
        ({"entry": None}, "Falta"),
        ({"entry": True}, "Falta"),
        ({"sl": float("nan")}, "válido"),
        ({"sl": -1}, "positivos"),
        ({"sl": 101}, "SL < entrada"),
        ({"tp1": 99}, "SL < entrada"),
        ({"tp2": 105}, "TP1 <= TP2"),
    ],
)
def test_rejects_invalid_buy_signals(change, message):
    with pytest.raises(SignalError, match=message):
        parse_signal({**BUY, **change}, max_risk_percent=2)


def test_rejects_sell_with_levels_on_the_wrong_side():
    with pytest.raises(SignalError, match="SL > entrada"):
        parse_signal({**SELL, "sl": 99}, max_risk_percent=2)


def test_invalid_signal_returns_422_and_writes_nothing(client, signal_file):
    response = post(client, {**BUY, "token": TOKEN, "risk_percent": 50})
    assert response.status_code == 422
    assert "Riesgo" in response.get_json()["error"]
    assert not signal_file.exists()
