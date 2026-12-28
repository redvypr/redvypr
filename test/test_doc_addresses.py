"""Runs the examples (>>>) of the chapter about addresses in doc/source/addresses.rst."""
import doctest
import pathlib


def test_examples():
    path = pathlib.Path(__file__).parent.parent / 'doc' / 'source' / 'addresses.rst'
    result = doctest.testfile(str(path), module_relative=False, encoding='utf-8')
    assert result.attempted > 30 and result.failed == 0
