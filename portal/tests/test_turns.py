import hashlib
import json

import pytest
from dori_portal.agent import turns


def test_create_stores_a_hash_of_the_instructions_not_the_text(conn):
    turn_id = turns.create(
        conn, now=5000, operator_email="jefa@ejemplo.com", instructions="SECRETO LARGO"
    )
    row = turns.get(conn, turn_id)
    assert row["instructions_hash"] == hashlib.sha256(b"SECRETO LARGO").hexdigest()
    assert "SECRETO" not in "".join(str(v) for v in dict(row).values())
    assert row["created_at"] == 5000 and row["pass_at"] is None and row["result"] is None


def test_close_records_the_whole_turn_and_mirrors_it_to_the_log(conn, tmp_path):
    # Escucha continua: ya no hay pase del operador (turns.mark_pass no existe más;
    # pass_at queda como columna inerte, siempre NULL) — DORI responde sola.
    log = tmp_path / "turnos.jsonl"
    turn_id = turns.create(conn, now=5000, operator_email="jefa@ejemplo.com", instructions="x")
    turns.close(
        conn,
        turn_id,
        now=5010,
        result="aire",
        answer="Yo creo que sí.",
        question="Dori, ¿sí?",
        first_audio_ms=640,
        audio_ms=5200,
        log_path=str(log),
    )
    row = turns.get(conn, turn_id)
    assert (row["pass_at"], row["closed_at"], row["result"]) == (None, 5010, "aire")
    assert row["answer"] == "Yo creo que sí." and row["question"] == "Dori, ¿sí?"
    assert row["first_audio_ms"] == 640 and row["audio_ms"] == 5200
    line = json.loads(log.read_text(encoding="utf-8").splitlines()[-1])
    assert (
        line["event"] == "turno"
        and line["ts"] == 5010
        and line["turn_id"] == turn_id
        and line["result"] == "aire"
    )
    assert line["first_audio_ms"] == 640 and "instructions" not in line
    assert "pass_at" not in line


def test_close_rejects_unknown_results_and_double_close(conn, tmp_path):
    log = str(tmp_path / "t.jsonl")
    turn_id = turns.create(conn, now=1, operator_email="a@b.c", instructions="x")
    with pytest.raises(ValueError, match="resultado"):
        turns.close(
            conn,
            turn_id,
            now=2,
            result="magia",
            answer="",
            question="",
            first_audio_ms=None,
            audio_ms=None,
            log_path=log,
        )
    turns.close(
        conn,
        turn_id,
        now=2,
        result="descartado",
        answer="",
        question="",
        first_audio_ms=None,
        audio_ms=None,
        log_path=log,
    )
    with pytest.raises(ValueError, match="cerrado"):
        turns.close(
            conn,
            turn_id,
            now=3,
            result="aire",
            answer="",
            question="",
            first_audio_ms=None,
            audio_ms=None,
            log_path=log,
        )


def test_close_succeeds_even_if_the_jsonl_mirror_cannot_be_written(conn, tmp_path, capsys):
    # I5: la fila ya se cerró en SQLite (UPDATE hecho) antes de intentar el espejo; un
    # fallo al escribir el espejo (disco lleno, permisos, el directorio que desapareció)
    # no puede devolver un 500 con la fila ya cerrada del otro lado. Se registra
    # "turno_sin_espejo" y se sigue.
    turn_id = turns.create(conn, now=1, operator_email="a@b.c", instructions="x")
    broken_log_path = str(tmp_path / "no-existe" / "turnos.jsonl")  # directorio inexistente
    turns.close(
        conn,
        turn_id,
        now=2,
        result="aire",
        answer="listo",
        question="",
        first_audio_ms=500,
        audio_ms=1000,
        log_path=broken_log_path,
    )
    row = turns.get(conn, turn_id)
    assert row["closed_at"] == 2 and row["result"] == "aire" and row["answer"] == "listo"
    out = capsys.readouterr().out
    assert "turno_sin_espejo" in out and str(turn_id) in out
    assert "OSError" in out or "FileNotFoundError" in out


def test_recent_is_newest_first(conn):
    for moment in (10, 20, 30):
        turns.create(conn, now=moment, operator_email="a@b.c", instructions="x")
    assert [row["created_at"] for row in turns.recent(conn, limit=2)] == [30, 20]
