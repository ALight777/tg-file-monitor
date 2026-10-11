"""Run inside AVDB: python /opt/avdb-paging/test_query_page.py."""
import unittest
from datetime import date, datetime, timezone
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session
from avdb_paged_api import query_page, Article


class PageTest(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine('sqlite://')
        Article.__table__.create(self.engine)
        self.db = Session(self.engine)
        for tid in range(1, 251):
            self.db.add(Article(tid=tid, number=None, title=f'item {tid}', section='国内成人',
                                magnet='magnet:?xt=urn:btih:test', publish_date=date(2026, 10, 7)))
        self.db.add(Article(tid=251, number='OTHER', title='other', section='亚洲无码', magnet='', publish_date=date(2026, 10, 7)))
        self.db.add(Article(tid=252, number='OLD', title='old', section='国内成人', magnet='', publish_date=date(2026, 10, 6)))
        self.db.add(Article(tid=253, number='FALLBACK', title='fallback', section='国内成人', magnet='', create_time=datetime(2026,10,7,tzinfo=timezone.utc)))
        self.db.commit()
        self.selects=[]
        event.listen(self.engine, 'before_cursor_execute', lambda conn,cursor,sql,params,ctx,many: self.selects.append(sql) if sql.startswith('SELECT') else None)

    def tearDown(self):
        self.db.close();self.engine.dispose()

    def page(self, **overrides):
        args=dict(keyword='', sections=['国内成人'], start_date=date(2026,10,7), page_size=100, cursor=None,snapshot=None)
        args.update(overrides)
        return query_page(self.db, **args)['data']

    def test_bounded_filtering_and_stable_cursor(self):
        first=self.page()
        self.assertEqual(len(first['items']),100)
        self.assertEqual(first['snapshot'],253)
        self.db.add(Article(tid=254, number='LATE', title='late', section='国内成人',magnet='',publish_date=date(2026,10,7)))
        self.db.commit()
        items=first['items'];page=first
        while page['next_cursor'] is not None:
            page=self.page(cursor=page['next_cursor'],snapshot=first['snapshot'])
            self.assertLessEqual(len(page['items']),100)
            items+=page['items']
        tids=[x['tid'] for x in items]
        self.assertEqual(len(tids),251)
        self.assertEqual(len(set(tids)),251)
        self.assertNotIn(251,tids);self.assertNotIn(252,tids);self.assertNotIn(254,tids)
        row_queries=[s for s in self.selects if 'article.title' in s]
        self.assertTrue(row_queries)
        self.assertTrue(all('LIMIT' in s and 'article.section IN' in s and 'coalesce' in s for s in row_queries))

    def test_title_keyword_with_null_number_and_literal_wildcard(self):
        self.assertTrue(self.page(keyword='item 249')['items'])
        self.assertEqual(self.page(keyword='%')['items'],[])

if __name__=='__main__':unittest.main()
