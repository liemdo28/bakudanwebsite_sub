"""GA4 coverage, release coverage, and preservation of existing page behavior."""
import json
from pathlib import Path
import re
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
ID = 'G-HRY9QS9CDN'
ADMIN_ID = 'G-3GZ2RYDR6M'

def git(*args):
    return subprocess.check_output(['git', '-c', 'safe.directory='+ROOT.as_posix(), '-C', str(ROOT), *args])

def pages():
    return [p for p in git('ls-files', '*.html').decode().splitlines()
            if not p.startswith(('.', 'evidence/', 'qa/', 'integrations/', 'deploy-backups/', 'work/'))]

class AnalyticsCoverage(unittest.TestCase):
    def test_all_pages_have_one_tag_in_head(self):
        for rel in pages():
            with self.subTest(page=rel):
                text=(ROOT/rel).read_text(encoding='utf-8')
                head=re.search(r'<head>(.*?)</head>',text,re.S|re.I)[1]
                self.assertEqual(len(re.findall(r'<script[^>]+src=[\"\'][^\"\']*googletagmanager.com/',text)),1)
                self.assertIn('https://www.googletagmanager.com/gtag/js?id='+ID,head)
                self.assertEqual(re.findall(r"gtag\(\s*['\"]config['\"]\s*,\s*['\"]([^'\"]+)",text),[ID, ADMIN_ID])
                self.assertNotRegex(text,r'GTM-[A-Z0-9]+|UA-\d+-\d+')
                self.assertNotRegex(text,r"gtag\(\s*['\"]event['\"]\s*,\s*['\"]page_view")

    def test_release_includes_all_pages(self):
        text=(ROOT/'.github/workflows/deploy-production.yml').read_text()
        entries=re.search(r'DEPLOY_SOURCE: >-\s+([^\n]+)',text)[1].split(',')
        # Retired/unserved URLs stay unpublished; their source is ready if restored later.
        retired={'blog-cms/index.html','blog-cms/post.html','ramen-near-la-cantera.html'}
        for rel in set(pages())-retired:
            self.assertTrue(any(rel==p or rel.startswith(p.rstrip('/')+'/') for p in entries),rel)

    def test_generated_articles_use_same_measurement_id(self):
        import sys
        sys.path.insert(0,str(ROOT/'scripts/campaign'))
        import render_template as rt
        manifest=json.loads((ROOT/'content/campaign/campaign-manifest.json').read_text())
        for entry in manifest['articles']:
            article=rt.load_article(entry['seq'],entry['slug'])
            html=rt.render_article_html(article,published_slugs=set())
            self.assertEqual(html.count('gtag/js?id='+ID),1)
            self.assertEqual(html.count("gtag('config', '"+ID+"')"),1)
            self.assertEqual(html.count("gtag('config', '"+ADMIN_ID+"')"),1)

    def test_migration_preserves_content_and_is_idempotent(self):
        import sys
        sys.path.insert(0,str(ROOT/'scripts'))
        import ga4_dual as dual
        for newline in (b'\n',b'\r\n'):
            sample=(b'<head>\n<script async src="https://www.googletagmanager.com/gtag/js?id=G-HRY9QS9CDN"></script>\n'
                    b"<script>gtag('config', 'G-HRY9QS9CDN');</script></head><body>Existing content</body>").replace(b'\n',newline)
            result=dual.migrate(sample)
            self.assertEqual(result.replace(newline+b"      gtag('config', 'G-3GZ2RYDR6M');",b''),sample)
            self.assertEqual(dual.migrate(result),result)
            with self.assertRaises(AssertionError):
                dual.migrate(result.replace(b'</head>',b"<script>gtag('config', 'G-3GZ2RYDR6M');</script></head>"))
            with self.assertRaises(AssertionError):
                dual.migrate(sample.replace(ID.encode(),b'G-UNEXPECTED'))

if __name__=='__main__':
    unittest.main(verbosity=2)
