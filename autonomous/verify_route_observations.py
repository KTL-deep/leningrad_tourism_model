"""Audit field measurements against, but do not calibrate, frozen V3 predictions."""
from argparse import ArgumentParser
from datetime import datetime, timezone
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
from statistics import median


def need(ok,message):
    if not ok:
        raise ValueError(message)


def digest(value):
    return sha256(json.dumps(value,ensure_ascii=False,allow_nan=False,sort_keys=True,
                             separators=(',',':')).encode()).hexdigest()


def number(value):
    return type(value) in (int,float) and isfinite(value)


def bindings(report):
    result={}
    for s in report['city_development']['scenarios']:
        metric=next((m for m in s.get('metrics',[]) if m.get('id')=='travel_time_s'),{})
        for name,role,field in [('baseline','corridor','before'),('alternative','alternative','after')]:
            feature=[f for f in s.get('map',{}).get('features',[]) if f.get('properties',{}).get('role')==role]
            weight=metric.get(field)
            if len(feature)==1 and number(weight) and weight>=0 and feature[0]['geometry'].get('type')=='LineString':
                result[(s['id'],name)]={'route_sha256':digest(feature[0]['geometry']),
                                        'predicted_seconds':weight}
    return result


def compare(report, report_sha, observations=None, *, now=None):
    need(report.get('schema_version')==3 and report.get('stage')=='spatial_city_assessment',
         'Expected V3 spatial report')
    rows=bindings(report)
    grouped={k:[] for k in rows}
    keys=set()
    if observations is not None:
        need(observations.get('schema_version')==1 and observations.get('report_sha256')==report_sha
             and observations.get('source_run_id')==report.get('source_run_id'),'Observation set is for a different report')
        need(isinstance(observations.get('observations'),list),'Expected observations array')
        for item in observations['observations']:
            key=item.get('id')
            need(isinstance(key,str) and bool(key.strip()) and key not in keys,'Missing or duplicate observation ID')
            keys.add(key)
            route=(item['scenario_id'],item['route'])
            need(route in rows and item.get('route_sha256')==rows[route]['route_sha256'],
                 'Field direction/geometry does not match the model route')
            need(item.get('measurement_type')=='independent_timed_full_walk' and
                 item.get('direction_matches') is True and item.get('full_route_matches') is True,
                 'Only independent, full-route directional walk timing is eligible')
            evidence=item.get('evidence_ref')
            need(isinstance(evidence,str) and evidence.strip(),'Independent evidence reference is required')
            ts=datetime.fromisoformat(item['observed_at'].replace('Z','+00:00'))
            need(ts.utcoffset() is not None and ts <= (now or datetime.now(timezone.utc)),
                 'Observation time must have timezone and not be future')
            duration=item.get('moving_seconds')
            need(number(duration) and duration>0,'Missing positive independent moving time')
            # Store residuals, not raw records containing observer or coordinates.
            grouped[route].append({'id':key,'observed_at':ts.astimezone(timezone.utc).isoformat(),
                                   'moving_seconds':duration,'evidence_ref':evidence,
                                   'residual_seconds':round(duration-rows[route]['predicted_seconds'],3)})
    routes=[]
    for (scenario,kind), item in rows.items():
        values=grouped[(scenario,kind)]
        routes.append(dict(scenario_id=scenario,route=kind,**item,
                           status='field_comparison' if values else 'unknown',
                           field_observation_count=len(values),
                           median_residual_seconds=median(x['residual_seconds'] for x in values) if values else None,
                           observations=values))
    return {'schema_version':1,'report_sha256':report_sha,'source_run_id':report.get('source_run_id'),
            'mode':'field_comparison' if keys else 'unknown_no_observations',
            'field_observation_count':len(keys),'calibration':None,'routes':routes,
            'limitations':['Archive replay checks reproducibility, not real travel time.',
                           'Measured residuals are descriptive; no speed is fitted and no representativeness, accessibility, policy or causal effect is established.']}


def main():
    parser=ArgumentParser(description=__doc__)
    parser.add_argument('--report',type=Path,required=True)
    parser.add_argument('--observations',type=Path)
    parser.add_argument('--out',type=Path,required=True)
    args=parser.parse_args()
    try:
        raw=args.report.read_bytes()
        obs=json.loads(args.observations.read_bytes()) if args.observations else None
        result=compare(json.loads(raw),sha256(raw).hexdigest(),obs)
        with args.out.open('x',encoding='utf-8') as fp:
            fp.write(json.dumps(result,ensure_ascii=False,allow_nan=False,sort_keys=True,indent=2)+'\n')
    except (OSError,ValueError,TypeError,KeyError) as err:
        parser.error(str(err))


if __name__=='__main__':
    main()
