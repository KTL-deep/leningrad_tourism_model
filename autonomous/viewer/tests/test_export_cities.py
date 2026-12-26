from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest

from export_cities import export

PBF='c'*64
RUN='e'*32
def entry(directory,city,slug):
    p=directory/f'{slug}.json'
    body={'schema_version':3,'stage':'spatial_city_assessment','sources':{'pbf':{'sha256':PBF}},
          'source_run_id':RUN,'city':city,'city_development':{'scenarios':[{'id':'S0'}],
          'map':{'type':'FeatureCollection','features':[]}}}
    p.write_text(json.dumps(body))
    return {'slug':slug,'city':city,'report':p.name,'sha256':sha256(p.read_bytes()).hexdigest(),
            'pbf_sha256':PBF,'run_id':RUN}

class Multi(unittest.TestCase):
    def test_links_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); mf=root/'manifest.json'
            mf.write_text(json.dumps({'method_url':'https://example.test/method','root_city':'one','cities':[
                entry(root,'Synthetic <one>','one'),entry(root,'Synthetic two','two')]}))
            out=root/'site'; export(mf,out)
            index=(out/'index.html').read_text(encoding="utf-8")
            self.assertIn('href="./cities/two.html"',index)
            page=(out/'cities/two.html').read_text(encoding="utf-8")
            self.assertIn('href="../index.html"',page)
            self.assertIn('href="./one.html"',page)
            self.assertIn('Synthetic &lt;one&gt;',page)
            self.assertIn('не означает, что потенциала развития нет',page)
            self.assertIn("'no-proposals'",page)
            with self.assertRaises(ValueError):
                export(mf,out)

    def test_hash_failure_never_creates_output(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); mf=root/'manifest.json'; e=entry(root,'Synthetic','one')
            e['sha256']='0'*64
            mf.write_text(json.dumps({'method_url':'https://example.test/method','cities':[e]}))
            with self.assertRaisesRegex(ValueError,'digest mismatch'):
                export(mf,root/'site')
            self.assertFalse((root/'site').exists())
