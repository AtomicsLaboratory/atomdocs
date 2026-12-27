from types import SimpleNamespace
import pytest
from atomdocs import PresentationError, TargetFormat
from atomdocs import presentation_profiles as profiles


def test_external_format_uses_contract_without_core_format_dependency(monkeypatch):
    contract=TargetFormat('test-html','text/html','.html',frozenset({'document'}))
    monkeypatch.setattr(profiles,'entry_points',lambda **kw:[SimpleNamespace(load=lambda:contract)])
    assert profiles.load_target_format('test-html') is contract


def test_duplicate_format_providers_are_rejected(monkeypatch):
    monkeypatch.setattr(profiles,'entry_points',lambda **kw:[object(),object()])
    with pytest.raises(PresentationError,match='exactly one'):
        profiles.load_target_format('test-html')


def test_extension_must_match_requested_identity(monkeypatch):
    wrong=TargetFormat('other','text/html','.html',frozenset({'document'}))
    monkeypatch.setattr(profiles,'entry_points',lambda **kw:[SimpleNamespace(load=lambda:wrong)])
    with pytest.raises(PresentationError,match='invalid'):
        profiles.load_target_format('test-html')
