import time

from dori_portal.agent import daily, exchange, portadas, trends
from dori_portal.agent.sources import CachedSource

from .conftest import EXCHANGE_PAYLOAD, PORTADAS_PAYLOAD, TRENDS_PAYLOAD
from .test_estudio import FakeResponse
from .test_flows import NOW


def fixed(name, payload, parse, *, delay=0.0, status=200):
    def get(url, **kwargs):
        time.sleep(delay)
        return FakeResponse(status, payload)

    return CachedSource(
        name=name,
        get=get,
        url=f"https://{name}.test",
        timeout_s=3,
        ttl_s=1800,
        now=lambda: NOW,
        parse=parse,
    )


def data(*, rates=200, covers=200, topics=200, delay=0.0):
    return daily.DailyData(
        rates=fixed("tc", EXCHANGE_PAYLOAD, exchange.parse, status=rates, delay=delay),
        covers=fixed("portadas", PORTADAS_PAYLOAD, portadas.parse, status=covers, delay=delay),
        topics=fixed("trends", TRENDS_PAYLOAD, trends.parse, status=topics, delay=delay),
        timezone="America/La_Paz",
        now=lambda: NOW,
        deadline_s=5,
    )


def test_all_three_blocks_in_order_with_the_rules_last():
    text = data().current()
    assert text.index("Tipo de cambio") < text.index("Portadas de hoy (17/09")
    assert text.index("Portadas de hoy") < text.index("El Alto: Bloqueo en la Ceja")
    for rule in daily.RULES:
        assert rule in text
    assert text.endswith(daily.RULES[-1])
    assert "vas directo al dato" in text.lower()
    assert "si piden las portadas de una ciudad o departamento" in text.lower()
    assert "de cuándo es el dato" not in text


def test_one_source_down_leaves_the_others():
    text = data(covers=503).current()
    assert "Portadas" not in text
    assert "Tipo de cambio" in text and "El Alto" in text


def test_without_news_there_are_no_news_rules():
    text = data(covers=503, topics=503).current()
    assert "Tipo de cambio" in text
    assert all(rule not in text for rule in daily.RULES)
    assert data(rates=503, covers=503, topics=503).current() == ""


def test_the_three_sources_are_queried_in_parallel():
    started = time.perf_counter()
    data(delay=0.3).current()
    assert time.perf_counter() - started < 0.6, "en serie serían 0,9 s"


def test_peek_never_touches_the_network():
    value = data()
    assert value.peek() == ""
    first = value.current()
    assert value.peek() == first


def test_a_source_that_hangs_past_the_deadline_does_not_hold_the_mint():
    # httpx limita cada operación, no el pedido entero (ni el DNS): el mint corta él.
    value = daily.DailyData(
        rates=fixed("tc", EXCHANGE_PAYLOAD, exchange.parse),
        covers=fixed("portadas", PORTADAS_PAYLOAD, portadas.parse, delay=1.0),
        topics=fixed("trends", TRENDS_PAYLOAD, trends.parse),
        timezone="America/La_Paz",
        now=lambda: NOW,
        deadline_s=0.2,
    )
    started = time.perf_counter()
    text = value.current()
    assert time.perf_counter() - started < 0.5
    assert "Portadas" not in text and "Tipo de cambio" in text and "El Alto" in text
