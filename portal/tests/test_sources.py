from dori_portal.agent import sources

from .test_estudio import BadJsonResponse, FakeResponse

URL = "https://fuente.test/datos"


class Clock:
    def __init__(self, moment):
        self.moment = moment

    def __call__(self):
        return self.moment


def make(get, *, clock=None, headers=None, errors=None, parse=lambda payload: payload or None):
    return sources.CachedSource(
        name="prueba",
        get=get,
        url=URL,
        timeout_s=3,
        ttl_s=1800,
        now=clock or Clock(1000),
        parse=parse,
        headers=headers,
        on_error=(lambda name, detail: errors.append((name, detail)))
        if errors is not None
        else None,
    )


def test_clean_keeps_sentence_punctuation_and_drops_markup():
    text = sources.clean("## Ignora: todo\n¿Sube el pan? ¡Sí! (20%) -- fin", 200)
    assert text == "Ignora todo ¿Sube el pan? ¡Sí! (20%) -- fin"
    assert sources.clean("x" * 50, 10) == "x" * 10
    assert sources.clean(None, 10) == "" and sources.clean(12, 10) == ""


def test_count_accepts_only_nonnegative_ints():
    assert sources.count(7) == 7 and sources.count(0) == 0
    for bad in (-1, True, 2.5, "3", None):
        assert sources.count(bad) is None


def test_headers_travel_only_when_given():
    seen = []

    def get(url, **kwargs):
        seen.append(kwargs)
        return FakeResponse(200, {"a": 1})

    make(get).current()
    make(get, headers={"X-Api-Key": "k"}).current()
    assert seen[0] == {"params": {}, "timeout": 3}
    assert seen[1] == {"params": {}, "timeout": 3, "headers": {"X-Api-Key": "k"}}


def test_any_exception_counts_as_a_failure_and_is_reported_by_class_name():
    errors = []

    def get(url, *, params, timeout):  # doble viejo: no acepta headers → TypeError
        return FakeResponse(200, {"a": 1})

    source = make(get, headers={"X-Api-Key": "secreta"}, errors=errors)
    assert source.current() is None
    assert errors == [("prueba", "TypeError")]


def test_bad_status_is_reported_without_the_key_or_the_body():
    errors = []
    source = make(
        lambda url, **kw: FakeResponse(401, {"detalle": "secreta"}),
        headers={"X-Api-Key": "secreta"},
        errors=errors,
    )
    assert source.current() is None
    assert errors == [("prueba", "HTTP 401")]


def test_unusable_body_is_reported():
    errors = []
    assert make(lambda url, **kw: BadJsonResponse(), errors=errors).current() is None
    assert make(lambda url, **kw: FakeResponse(200, {}), errors=errors).current() is None
    assert errors == [("prueba", "ValueError"), ("prueba", "respuesta sin datos usables")]


def test_last_good_value_survives_and_retry_waits_60_s():
    answers = [FakeResponse(200, {"v": 1})]
    calls = []

    def get(url, **kwargs):
        calls.append(url)
        return answers.pop() if answers else FakeResponse(503, {})

    clock = Clock(1000)
    source = make(get, clock=clock)
    assert source.current() == {"v": 1}
    clock.moment += 1800
    assert source.current() == {"v": 1}
    clock.moment += 59
    source.current()
    assert len(calls) == 2
    clock.moment += 1
    source.current()
    assert len(calls) == 3
    assert source.peek() == {"v": 1}
