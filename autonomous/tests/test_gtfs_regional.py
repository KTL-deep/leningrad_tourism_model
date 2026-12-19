import io
import csv
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

from gtfs_regional import analyze, TimetableError

ROOT = Path(__file__).resolve().parents[1]
DAY = "2026-12-19"


def txt(headers, lines):
    out = io.StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(headers.split(","))
    writer.writerows(lines)
    return out.getvalue()


class ScheduleTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)

    def fixture(self, *, repeated_exception=False, invalid_order=False, exceptions_only=False,
                flex=False, invalid_date=False):
        zpath = self.root / "timetable.zip"
        rows = []
        for tid, depart in [("added", "24:03:00"), ("removed", "24:01:00"),
                            ("one", "08:00:00"), ("frequency", "09:00:00"), ("flex", "09:00:00")]:
            h,m,s = (int(k) for k in depart.split(":"))
            def c(add):
                return f"{h:02}:{m+add:02}:{s:02}"
            rows.extend([(tid,c(0),c(0),"A",1,0,1,1,""),
                         (tid,c(1),c(1),"C",2,3,2,1,""),
                         (tid,c(2),c(2),"C",3,1,0,0,""),
                         (tid,c(3),c(3),"B",4,1,0,1,"X" if flex and tid=="flex" else ""),
                         (tid,c(4),c(4),"A",5,0,0,1,""),
                         (tid,c(0 if invalid_order else 5),c(0 if invalid_order else 5),"B",6,1,0,1,"")])
        calendar = [("wk",1,1,1,1,1,1,1,20261201,20261231),("cancel",1,1,1,1,1,1,1,20261201,20261231)]
        dates = [("extra",20261219,1),("cancel",20261219,2)]
        if exceptions_only:
            dates += [("wk",20261219,1)]
        if repeated_exception:
            dates.append(("extra",20261219,2))
        with zipfile.ZipFile(zpath,"w") as z:
            z.writestr("agency.txt",txt("agency_name,agency_url,agency_timezone",[("Carrier","https://example.test","Europe/Moscow")]))
            z.writestr("routes.txt",txt("route_id,route_type",[("r",2)]))
            z.writestr("trips.txt",txt("route_id,service_id,trip_id",
                                      [("r",sid,tid) for sid,tid in (("wk","one"),("cancel","removed"),
                                       ("extra","added"),("wk","frequency"),("wk","flex"))]))
            z.writestr("stops.txt",txt("stop_id,stop_name,stop_lat,stop_lon",
                                      [("A","A",60.1,29.3),("B","B",60.8,29.6),("C","C",60.2,29.4)]))
            z.writestr("stop_times.txt",txt("trip_id,arrival_time,departure_time,stop_id,stop_sequence,pickup_type,drop_off_type,timepoint,location_id",rows))
            if not exceptions_only:
                z.writestr("calendar.txt",txt("service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date",calendar))
            z.writestr("calendar_dates.txt",txt("service_id,date,exception_type",dates))
            z.writestr("frequencies.txt",txt("trip_id,start_time,end_time,headway_secs",[("frequency","10:00:00","12:00:00",600)]))
            if invalid_date:
                z.writestr("feed_info.txt",txt("feed_publisher_name,feed_publisher_url,feed_lang,feed_start_date,feed_end_date",
                                               [("Agency","https://example.test","ru",20260101,20261218)]))
        m = {"schema_version":1,"feed_sha256":hashlib.sha256(zpath.read_bytes()).hexdigest(),
             "source_url":"https://example.test/feed.zip","source_authority":"Example Agency",
             "authority_evidence_url":"https://example.test/evidence",
             "reuse_basis":"Synthetic test fixture only","published_on":"2026-11-01","retrieved_on":"2026-12-19",
             "valid_from":"2026-12-01","valid_through":"2026-12-31","city_ids":["a","b","c"],
             "stop_city":[{"stop_id":x,"city_id":x.lower(),"validation":"verified_stop_location",
                           "evidence_url":"https://example.test/validate"} for x in "ABC"]}
        return zpath,m

    def test_calendar_exceptions_ordering_and_24_hour_times(self):
        for setting in (False,True):
            with self.subTest(exception_only=setting):
                p,m=self.fixture(exceptions_only=setting,flex=True)
                result=analyze(p,m,DAY)
                self.assertEqual(result["status"],"scheduled_only")
                self.assertEqual(result["timezone"],"Europe/Moscow")
                self.assertIsNone(result["observed_service"])
                self.assertEqual(len(result["connections"]),1)
                row=result["connections"][0]
                self.assertEqual((row["from_city_id"],row["to_city_id"]),("a","b"))
                self.assertEqual(row["trip_ids"],["one","added"])
                self.assertEqual(row["scheduled_trip_count"],2)
                self.assertEqual(row["latest_departure"],"24:03:00")
                self.assertEqual(result["counts"]["excluded_frequency_templates"],1)
                self.assertEqual(result["counts"]["excluded_flexible_trips"],1)

    def test_bad_calendar_and_time_and_wrong_hash_rejected(self):
        for with_error,why in (("repeated_exception","calendar exception"),("invalid_order","backwards"),("invalid_date","outside declared")):
            with self.subTest(case=with_error):
                p,m=self.fixture(**{with_error:True})
                with self.assertRaisesRegex(TimetableError,why):
                    analyze(p,m,DAY)
        p,m=self.fixture()
        m["feed_sha256"]="0"*64
        with self.assertRaisesRegex(TimetableError,"do not match"):
            analyze(p,m,DAY)

    def test_unverified_mapping_rejected(self):
        p,m=self.fixture()
        m["stop_city"][0]["validation"]="from_name_only"
        with self.assertRaisesRegex(TimetableError,"verification basis"):
            analyze(p,m,DAY)

    def test_no_feed_unavailable_not_zero(self):
        v=analyze(service_date=DAY)
        self.assertEqual(v["status"],"unavailable")
        self.assertIsNone(v["observed_service"])
        self.assertEqual(v["connections"], [])

    def test_cli_success_and_error_are_distinct(self):
        p,m=self.fixture(flex=True)
        q=self.root/"manifest.json"
        q.write_text(json.dumps(m),encoding="utf-8")
        cmd=[sys.executable,"-B",str(ROOT/"gtfs_regional.py"),"--gtfs",str(p),"--provenance",str(q),"--date"]
        for d,code,status in ((DAY,0,"scheduled_only"),("2025-01-01",2,"unavailable")):
            run=subprocess.run(cmd+[d],capture_output=True,check=False,text=True)
            self.assertEqual(run.returncode,code,run.stdout)
            self.assertEqual(json.loads(run.stdout)["status"],status)


if __name__=="__main__":
    unittest.main()
