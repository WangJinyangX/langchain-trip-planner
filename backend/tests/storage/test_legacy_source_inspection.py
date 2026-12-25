"""Pure independent legacy source evidence boundaries; no real data or driver."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import hashlib
import json

import pytest

from app.storage.contracts import IndexFamily,canonical_json
from scripts import inspect_legacy_index_source as source

K,H=IndexFamily.KNOWLEDGE,IndexFamily.HISTORY
IDENTITY={"provider":"compatible","endpoint":"https://example.invalid/v1",
          "model":"synthetic-3072","dimensions":3072}
def manifest(label):
    return {K.value:K.value+"_"+label,H.value:H.value+"_"+label,"embedding_identity":IDENTITY}


def test_retained_identity_must_point_to_the_same_collection_and_exact_bytes(tmp_path):
    root=tmp_path/".local";root.mkdir()
    proof=root/"historical.json";proof.write_bytes(canonical_json(manifest("old")))
    entry={"manifest":"historical.json","sha256":hashlib.sha256(proof.read_bytes()).hexdigest()}
    assert source.retained_source(root,entry,K,K.value+"_old")== (IDENTITY,entry["sha256"])
    with pytest.raises(ValueError,match="does not identify"):
        source.retained_source(root,entry,K,K.value+"_different")
    with pytest.raises(ValueError,match="SHA differs"):
        source.retained_source(root,{**entry,"sha256":"0"*64},K,K.value+"_old")
    with pytest.raises(ValueError,match="private relative"):
        source.retained_source(root,{**entry,"manifest":"../historical.json"},K,K.value+"_old")


def test_rebuild_manifest_requires_actual_recognized_state_and_exact_family():
    assert source.identity_from_manifest({"status":"building","names":manifest("b")},H,H.value+"_b")==IDENTITY
    with pytest.raises(ValueError,match="Unrecognized historical"):
        source.identity_from_manifest({"status":"unknown","names":manifest("b")},H,H.value+"_b")
    with pytest.raises(ValueError,match="does not identify"):
        source.identity_from_manifest(manifest("b"),K,H.value+"_b")
    wrong=manifest("b");wrong["embedding_identity"]={**IDENTITY,"dimensions":True}
    with pytest.raises(ValueError):
        source.identity_from_manifest(wrong,K,K.value+"_b")


def test_all_retained_collections_must_have_real_manifest_and_no_silent_omissions(tmp_path,monkeypatch):
    root=tmp_path/".local";root.mkdir()
    active=manifest("active");retained=manifest("old")
    historical=root/"historical.json";historical.write_bytes(canonical_json(retained))
    digest=hashlib.sha256(historical.read_bytes()).hexdigest()
    names=[active[K.value],active[H.value],retained[K.value],retained[H.value]]
    collections=[SimpleNamespace(name=n) for n in names]
    plan={retained[K.value]:{"manifest":"historical.json","sha256":digest},
          retained[H.value]:{"manifest":"historical.json","sha256":digest}}
    metric=Mock(return_value=("l2","a"*64))
    read=Mock(return_value=())
    monkeypatch.setattr(source,"observed_metric",metric)
    monkeypatch.setattr(source,"contents",read)
    result=source.inspect_collections(root,collections,active,{},plan,root,"b"*64,None)
    assert set(result)==set(names) and len(read.call_args_list)==4
    assert result[retained[K.value]]["embedding_source_sha256"]==digest
    assert result[active[H.value]]["embedding_source_sha256"]=="b"*64
    assert all(row["observed_count"]==0 and len(row["observed_manifest_sha256"])==64
               and len(row["observed_ordered_manifest_sha256"])==64 for row in result.values())
    for invalid in ({},{retained[K.value]:plan[retained[K.value]]},
                    {**plan,"unexpected":plan[retained[K.value]]}):
        with pytest.raises(ValueError,match="Every actual retained"):
            source.inspect_collections(root,collections,active,{},invalid,root,"b"*64,None)
    with pytest.raises(ValueError,match="inventory"):
        source.inspect_collections(root,collections[:-3],active,{},plan,root,"b"*64,None)


def test_active_building_inventory_is_not_inferred(tmp_path):
    root=tmp_path/".local";root.mkdir()
    active=manifest("active")
    collections=[SimpleNamespace(name=active[K.value]),SimpleNamespace(name=active[H.value])]
    with pytest.raises(ValueError,match="inventory"):
        source.inspect_collections(root,collections,active,{"status":"building","names":manifest("missing")},{},root,"a"*64,"b"*64)
    with pytest.raises(ValueError,match="inventory"):
        source.inspect_collections(root,collections+collections,active,{}, {},root,"a"*64,None)


def test_inspection_never_opens_a_clone_without_explicit_write_free_scope():
    args=SimpleNamespace(confirm_isolated_write_free_window=False)
    with pytest.raises(ValueError,match="Explicit authorized"):
        source.inspect_source(args)
