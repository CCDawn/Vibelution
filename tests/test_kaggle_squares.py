"""Squares v20 local acceptance, independent of the solver and team account."""

import hashlib
import math

import pytest

from core.research.kaggle.squares import CandidateError, evaluate

HEADER = b"id,n,square_id,x,y,angle\r\n"


def test_partial_reordered_layout_and_grid_penalty():
    data = HEADER + b"1,2,1,1.5,.5,0\r\n0,2,0,5e-1,.5,0\r\n"
    result = evaluate(data)
    assert result.csvSha256 == hashlib.sha256(data).hexdigest()
    assert result.rows == 2
    assert (result.accepted, result.missing, result.invalid) == (1, 999, 0)
    assert result.score == pytest.approx(28.937669916550586, abs=1e-11)
    assert result.sides[1] == 2
    assert len(result.sides) == 1000 and result.sides.count(None) == 999


def test_rotated_single_square_is_measured_without_clipping_to_grid():
    result = evaluate(HEADER + b"0,1,0,-20,20,.7853981633974483\n")
    assert result.sides[0] == pytest.approx(math.sqrt(2))
    assert result.score == pytest.approx(28.937669916550586 + math.sqrt(2) - 1)


@pytest.mark.parametrize(
    "tail",
    [
        b"",
        b"0,0,0,1,1,1",
        b"0,1001,0,0,0,0",
        b"0,2,0,0,0,0",
        b"0,1,1,0,0,0",
        b"1,1,0,0,0,0",
        b"0,1,0,0,0,0,1",
        b"0,2,0,0,0,0\n0,2,1,1,0,0",
        b"0,2,0,0,0,0\n1,2,0,1,0,0",
        b"0,2,0,0,0,0\n1,2,1,0,0,0",
        b"0,2,0,0,0,0\n1,2,1,.99,0,0",
        b"0,2,0,-.01,0,0\n1,2,1,1.1,0,.7853981633974483",
        b"0,2,0,0,0,0\n1,2,1,.99999999999999999999999999999999999,0,0",
        b"0,1,0,inf,0,0",
        b"0,1,0,NaN,0,0",
        b"0,1,0,0,0,100.1",
        b"0,1,0,0,-10001,0",
        b"0,1,0,1_2,0,0",
        b"0,1,0,1e30000,0,0",
        b'0,1,0,"1,0,0',
        b"0,1,0,\xff,0,0",
        b"0,1,0," + b"1" * 101 + b",0,0",
    ],
)
def test_corrupt_or_partial_puzzle_cannot_be_promoted(tail):
    with pytest.raises(CandidateError):
        evaluate(HEADER + tail)


def test_unrecognized_schema_rejected():
    with pytest.raises(CandidateError):
        evaluate(b"id,n,square_id,y,x,angle\n0,1,0,0,0,0\n")


def test_rotated_near_contact_on_opposite_sides_of_roundoff():
    # A diamond against a vertical edge at dx = 1/2 + sqrt(1/2).
    prefix = HEADER + b"0,2,0,0,0,0\n1,2,1,"
    suffix = b",0,0.7853981633974483\n"
    assert evaluate(prefix + b"1.2071067811865476" + suffix).accepted == 1
    with pytest.raises(CandidateError):
        evaluate(prefix + b"1.2071067811865475" + suffix)
