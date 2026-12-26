import json
import os
from pathlib import Path
import tempfile
from unittest.mock import patch
import pytest
import thesis
import regional_workflow as wf
from development.decision_dossier import controls, sensitivity, timed_chain

def test_independent_and_joint_differ_at_same_resource_and_preserve_ids():
    m={"A":{1,2,3,4},"B":{1,2,5},"C":{3,4,6}}
    k=controls(m,set(range(1,7)),budget=2)[1]
    assert k["independent_site_ids"]==["A","B"] and k["independent_both_delta"]==5
    assert k["joint_site_ids"]==["B","C"] and k["joint_both_delta"]==6
    assert k["possible_sets"]==3 and k["distinct_unions"]==3
    assert controls(m,set(),budget=1)[0]["joint_both_delta"]==0
    assert controls(m,{1},budget=1,cap=1)[0]["joint_site_ids"] is None

def test_sensitivity_does_not_convert_missing_to_zero_or_round_through_boundary():
    rows=[{"arrival_status":"within","food_status":"within","arrival_minutes":10.000,"food_minutes":1},
          {"arrival_status":"unknown","food_status":"unknown"},
          {"arrival_status":"beyond","food_status":"unknown","arrival_minutes":40}]
    out=sensitivity(rows)
    assert (out[0]["both"],out[0]["unknown"],out[0]["gap"])==(0,2,1)
    assert (out[1]["both"],out[1]["unknown"],out[1]["gap"])==(1,1,1)

def test_retiming_does_not_invent_new_meal_hours_or_visit():
    profile=dict(start_min=600,visit_min=45,meal_min=30,limit_min=240)
    row={"legs":[{"walk_seconds":1800},{"walk_seconds":300},{"walk_seconds":300}],
         "status":"does_not_fit_reported_schedule","meal_window":"not_established"}
    assert timed_chain(row,profile,attraction_start=1700)["result"]=="misses_hypothetical_session"
    v=timed_chain(row,profile,attraction_start=1800)
    assert v["result"]=="spatially_fits_meal_window_unknown" and v["total_seconds"] is None
    assert not v["confirmed"]
    assert timed_chain(row|{"legs":row["legs"][:2]},profile)["result"]=="no_complete_directed_chain"

def test_full_reference_diff_detects_same_length_geometry_changed_and_duplicate_payload():
    a=b'<script id="trip-data" type="application/json">{"line":[[1,2],[4,5]]}</script>'
    b=a.replace(b'[4,5]',b'[5,4]')
    assert not thesis.compare_pages(a,b,"trip-data",thesis.sha(a))["all_payload_fields_equal"]
    with pytest.raises(ValueError):thesis.payload((a+a).decode(),"trip-data")
    with pytest.raises(ValueError):thesis.compare_pages(a,b,"trip-data","0"*64)

def test_zero_cities_write_failed_not_six_roads_or_a_publishable_site(tmp_path):
    failures={c:{"reason":"test provider unavailable","error_kind":"OSError"} for c in wf.CITIES}
    out=tmp_path/"nested"/"case"
    with patch.object(wf,"run_fresh",return_value=({},failures,None)):
        assert wf.main(["--develop","--out",str(out)])==2
    state=json.loads((out/"run-status.json").read_bytes())
    m=json.loads((out/"run-manifest.json").read_bytes())
    assert state["state"]==m["status"]=="failed" and not state["publishable"]
    assert len(state["missing"])==6 and m["phase_status"]["regional_road_network"]=="blocked_incomplete_cohort"
    assert not (out/"regional-road-network.json").exists() and not (out/"site").exists()
    original=(out/"run-status.json").read_bytes()
    assert wf.main(["--develop","--out",str(out)])==2
    assert (out/"run-status.json").read_bytes()==original

def test_provider_exceptions_not_success(tmp_path):
    out=tmp_path/"run"
    with patch.object(wf,"run_fresh",side_effect=OSError("test source unavailable")):
        assert wf.main(["--develop","--out",str(out)])==2
    assert json.loads((out/"run-status.json").read_bytes())["state"]=="failed"
    assert not (out/"run-manifest.json").exists()

@pytest.mark.skipif(not os.environ.get("VKR_TEST_EVIDENCE_ZIP"),reason="Approved frozen six-city ZIP not supplied")
def test_real_six_city_reference_to_decision_screen(tmp_path):
    out=tmp_path/"ВКР без сети"
    with patch("socket.socket.connect",side_effect=AssertionError("network is forbidden")):
        assert thesis.main(["--evidence-zip",os.environ["VKR_TEST_EVIDENCE_ZIP"],"--out",str(out)])==0
    d=json.loads((out/"decision/city-dossiers.json").read_bytes())
    assert [v["city"] for v in d]==list(wf.CITIES)
    lp=next(v for v in d if v["city"]=="Лодейное Поле")
    s=next(v for v in lp["scenario_cards"] if v["id"]=="S2")
    assert (s["both_before"],s["both_after"],s["arrival_delta"],s["uses_site"])==(49,66,0,False)
    assert lp["hypothetical_session"]["confirmed"] is False and lp["hypothetical_session"]["total_seconds"] is None
    for cid in wf.CITY_IDS.values():
        sample=json.loads((out/"decision/nodes"/cid/"sample-trips.json").read_bytes())
        assert len(sample["selected_ids"])==24 and sample["summary"]["models"]["S0"]["status_counts"]=={"not_computed":24}
    assert (out/"field-protocol"/"observer").is_dir()
    assert len(thesis.payload((out/"decision/index.html").read_text(encoding="utf-8"),"decision-data"))==6

def test_five_cities_survive_but_do_not_create_full_region(tmp_path):
    from test_compare_city_runs import fixture
    cities=list(wf.CITIES); results={}
    for i,city in enumerate(cities[:-1],1):
        v=fixture(city,i);v["cache_identity"]=str(i)*64;v["source_run_id"]=v["cache_identity"][:32]
        v["methodology"].update(id="synthetic",classifier="test",surrounding_m=5000)
        for r in ("pbf","network","poi"):v["sources"][r]["size"]=1
        results[city]=(v,wf.canon(v))
    out=tmp_path/"five"
    with patch.object(wf,"run_fresh",return_value=(results,{cities[-1]:{"reason":"fixture missing","error_kind":"OSError"}},None)):
        assert wf.main(["--develop","--out",str(out)])==2
    state=json.loads((out/"run-status.json").read_bytes());manifest=json.loads((out/"run-manifest.json").read_bytes())
    assert state["state"]=="partial" and not state["publishable"] and [r["city"] for r in state["missing"]]==[cities[-1]]
    assert len(list(out.glob("city-*.json")))==5 and manifest["phase_status"]["regional_road_network"]=="blocked_incomplete_cohort"
    assert not (out/"regional-road-network.json").exists() and not (out/"development").exists()

def test_attachment_sensitivity_keeps_denominator_and_direct_distinction():
    from development.decision_context import attach_sensitivity
    def r(att,off):
        return dict(role="attraction",attached=True,attachment=att,offset_m=off,arrival_axis="within",food_axis="within")
    values=attach_sensitivity([r("mapped_network_node",0),r("conditional_nearby_node",0),r("conditional_nearby_node",28)])
    assert [v["both_within"] for v in values]==[3,3,2,1] and [v["denominator"] for v in values]==[3]*4

def test_old_choice_retained_before_reselect_missing_site_not_zero():
    from development.revision import revise
    a=dict(city="Город",source_pbf_sha256="old",all_ids=["b","c"],arrival_within_ids=["b"],baseline_both=0,
           selected_site_ids=["old"],food_gain_ids_by_site={"old":["b"]})
    b=a|dict(source_pbf_sha256="new",all_ids=["b","n"],selected_site_ids=["new"],food_gain_ids_by_site={"new":[]})
    r=revise(a,b)
    assert r["old_on_old"]["joint_delta"]==1 and r["old_on_new"]["joint_delta"] is None and r["new_on_new"]["joint_delta"]==0
    assert r["landmark_jaccard"]==1/3 and r["entered_ids"]==["n"] and r["left_ids"]==["c"]

def test_unknown_hours_do_not_become_a_calendar_or_field_confirmation():
    from development.timeline_evidence import operational
    for status in ("structural_only_unknown_hours","dated_slot_booking_required","fits_reported_osm_hours"):
        r=operational(dict(status=status,total_seconds=8000,structural_min_seconds=6000))
        assert r["actual_visit_seconds"] is None and r["lower_bound_seconds"]==6000
        assert (r["declared_hours_model_seconds"]==8000)==(status=="fits_reported_osm_hours")

def test_config_has_exact_unicode_city_names_and_detects_parameter_drift():
    assert tuple(thesis.EXPERIMENT["cities"])==wf.CITIES
    c={"city_development":{"thresholds":{"minutes":15,"snap_m":50,"speed_m_s":1.25}},
       "methodology":{"threshold_minutes":15,"attachment_limit_m":50,"walking_speed_m_s":1.25,"surrounding_m":5000}}
    t={"profile":dict(thesis.EXPERIMENT["trip_profile"])}
    thesis.check_experiment(c,t)
    c["methodology"]["walking_speed_m_s"]=1.5
    with pytest.raises(ValueError):thesis.check_experiment(c,t)

def test_great_circle_control_uses_existing_endpoints_and_same_visits():
    from development.timeline_evidence import geometrical_control
    p={"visit_min":45,"meal_min":30}
    r=geometrical_control({"status":"structural_only_unknown_hours","legs":[{"line":[[30,60],[30,60]],"walk_seconds":3000}]*3},p,1.25)
    assert r["straight_seconds_plus_dwell"]==4500 and r["network_seconds_plus_dwell"]==13500
    assert r["straight_fits_180"] is True and r["network_fits_180"] is False
    assert geometrical_control({"status":"no_path","legs":[]},p,1.25)["network_seconds_plus_dwell"] is None

def test_resume_requires_same_city_digest_snapshot_and_limits(tmp_path):
    import city_checkpoints as cp
    opts=cp.profile("Луга","ЛО","a"*64,"stamp","b"*64,24,16)
    city={"city":"Луга","methodology":{"code_sha256":"b"*64},"sources":{"pbf":{"sha256":"a"*64}}}
    raw=wf.canon(city)+b"\n";cp.write(tmp_path,opts,city,raw)
    assert cp.load(tmp_path,opts)==(city,raw)
    with pytest.raises(ValueError):cp.load(tmp_path,opts|{"max_pairs":2})
    doc=cp.checkpoint_path(tmp_path,"Луга");v=json.loads(doc.read_bytes());v["report_utf8"]+=" ";doc.write_bytes(wf.canon(v))
    with pytest.raises(ValueError):cp.load(tmp_path,opts)
