"""Stepping over ports another program has reserved (modules/local_ports.py)."""

import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "modules"))

import local_ports


def _block(length):
    """Refuses ``length`` times, then grants, like a reserved run of ports."""
    asked = {"n": 0}

    def granted():
        asked["n"] += 1
        return asked["n"] > length
    return granted


def test_a_reserved_block_is_stepped_over():
    assert local_ports.step_over_reserved(_block(1976)) == 1976


def test_nothing_is_asked_twice_when_ports_are_free():
    assert local_ports.step_over_reserved(_block(0)) == 0


def test_it_gives_up_rather_than_asking_for_ever():
    assert local_ports.step_over_reserved(lambda: False, limit=50) == 50


def test_only_the_reservation_error_counts_as_refused(monkeypatch):
    class Refusing:
        def __init__(self, code):
            self.code = code

        def __call__(self, *_):
            return self

        def bind(self, _address):
            error = OSError("no")
            error.winerror = self.code
            raise error

        def close(self):
            pass

    monkeypatch.setattr(local_ports.socket, "socket", Refusing(10013))
    assert local_ports._automatic_port_granted() is False
    monkeypatch.setattr(local_ports.socket, "socket", Refusing(10055))
    assert local_ports._automatic_port_granted() is True


def test_the_watch_goes_on_until_stopped(monkeypatch):
    calls = []
    monkeypatch.setattr(local_ports, "step_over_reserved", lambda: calls.append(1))
    stop = local_ports.keep_clear(interval=0.01)
    time.sleep(0.2)
    stop.set()
    assert len(calls) >= 2
