"""九项离线故障回归。所有输入均为模拟数据。"""
import io
import json
import os
import sys
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from http.client import IncompleteRead

src = Path(__file__).resolve().parent
sys.path.insert(0, str(src))
import news_daily as daily
import news_discovery as discovery
import agent_snapshot_ingest as ingest
import run_news
import incremental_monitor as inc

day = date(2026, 12, 2)
stamp = datetime(2026, 12, 2, 10, tzinfo=daily.BEIJING)

def rss(rows):
    return ('<rss><channel>' + ''.join('<item><title>'+title+'</title><link>https://example.test/'+path+
        '</link><pubDate>'+pub+'</pubDate></item>' for title,path,pub in rows) + '</channel></rss>').encode()

class TestPreRelease(unittest.TestCase):
    def setUp(self):
        self.out = TemporaryDirectory()
        self.addCleanup(self.out.cleanup)
        self.d = Path(self.out.name)
        for mock in [patch.dict(os.environ, {'TRADE_NEWS_USE_DEEPSEEK':'0','DEEPSEEK_API_KEY':''}),
                     patch('socket.socket.connect',side_effect=AssertionError("禁止联网"))]:
            mock.start()
            self.addCleanup(mock.stop)
        self.feed = daily.Source('fake_feed','测试港口','东亚及东南亚','https://example.test/rss','rss','trade',market_id='sg')
        self.base = dict(id='sg',name='新加坡',region='东亚及东南亚',state='failed',detail='无直接结果')
        self.cli = ['news_daily.py','--day',str(day),'--brief-dir',str(self.d),'--status-file',str(self.d/'status.json'),
                    '--markets',str(run_news.MARKETS),'--sources',str(run_news.FEEDS)]

    def test_01_feed_alone_is_not_verified(self):
        """只返回订阅，原文未打开，不能标为原文已核实。"""
        with patch.object(daily,'build_opener') as op:
            op.return_value.open.return_value=io.BytesIO(rss([('Port Closure','a',stamp.isoformat())]))
            chk,items = daily.fetch_source(self.feed,day)
            mapped = daily.market_feed_notices(items,[self.base])
            result = daily.publish_market_checks(self.d,day,mapped,[self.base],{}, {'sg':[chk]})['markets'][0]
        self.assertFalse(result['state']=='verified' and op.return_value.open.call_count==1,
                         f"只请求了订阅页，未读正文，却返回 {result['state']} / {result['detail']}")

    def test_02_distinct_markets(self):
        """两地标题一样但机构和链接都不同，需分别保留待核。"""
        notices=[]
        for mid,name in [('sg','新加坡'),('jp','日本')]:
            u='https://'+mid+'.example.test/1'
            notices.append(daily.Notice(daily.Source(mid,name,'东亚及东南亚',u,'market'),'Port Closure','',u,stamp))
        self.assertEqual(len(daily.deduplicate(notices)),2,'两个不同市场的同名公告被合并')

    def snap(self, seq, items):
        self.snapshot=self.d/'snap.json'
        version=f'2026-12-02T{seq:02d}:00:00+08:00'
        self.snapshot.write_text(json.dumps({'checked_at':version,'sources':[{'id':'us_federal_register',
              'complete':True,'items':items}]}),encoding='utf-8')
        self.queue=self.d/'queue.jsonl'
        output=io.StringIO()
        with redirect_stdout(output):
            rc=ingest.run(src/'incremental_sources.json',self.snapshot,self.d/'state.json',
                          self.queue,self.d/'metrics.csv',False)
        self.assertEqual(rc,0)
        q=self.queue.read_text(encoding='utf-8').splitlines() if self.queue.exists() else []
        return len(q),json.loads(output.getvalue())

    def test_03_overflow(self):
        """当次只收30条时，剩余候选应能在下轮补入。"""
        self.snap(1,[])
        rows=[dict(title='Trade notice '+str(i),url='https://example.test/'+str(i)) for i in range(35)]
        n,meta=self.snap(2,rows)
        total,again=self.snap(3,rows)
        self.assertEqual(total,35,f"本轮报新增 {meta.get('new_items')}，写入 {n}，再跑报新增 {again.get('new_items')}，累计 {total}")

    def test_04_material_update(self):
        """同一公告修改关键内容和发布时间后要重新进入待核。"""
        old=dict(title='Port status',url='https://example.test/a',published_at='2026-12-01',summary='Port open')
        self.snap(1,[old])
        count,_=self.snap(2,[dict(old,published_at='2026-12-02',summary='Port closed for cargo')])
        self.assertEqual(count,1,'公告标题和网址未变，从开放改为停运，增量队列为空')

    def test_05_write_interruption(self):
        """候选队列写入失败后，原快照重试应当可恢复。"""
        self.snap(1,[])
        rows=[dict(title='Port closure',url='https://example.test/port')]
        try:
            with patch.object(inc,'append_queue',side_effect=OSError('模拟写入中断')):
                self.snap(2,rows)
        except OSError:
            pass
        count,retry=self.snap(2,rows)
        self.assertEqual(count,1,f"重试后写入 {count}，重复跳过={retry.get('duplicate_snapshot_skipped')}")

    def test_06_failed_market_scan(self):
        """全部来源未查完时，市场单查模式不该以普通成功状态退出。"""
        def unavailable(source,_):
            return daily.Check(source.id,source.label,source.region,'failed',detail='模拟暂时不可达'),[]
        markets=[dict(id=m.id,name=m.name,region=m.region,state='incomplete',detail='待核',pending_candidates=1)
                 for m in discovery.load_markets(run_news.MARKETS)]
        with patch.object(sys,'argv',self.cli+['--market-scan-only']),patch.object(daily,'market_news',return_value=([],markets)),\
             patch.object(daily,'fetch_source',side_effect=unavailable),redirect_stdout(io.StringIO()):
            rc=daily.main()
        self.assertNotEqual(rc,0,'56 个市场均待核，15 个订阅全失败，市场单查仍返回 0')

    def test_07_interrupted_feed(self):
        """一条订阅读取中断时要保留其余成功的结果。"""
        other=daily.Source('good_feed','完好订阅','全球','https://example.test/good','rss','trade')
        def reply(req,**kwargs):
            if req.full_url==self.feed.url:
                bad=io.BytesIO(b'')
                def interrupted(n=-1):
                    raise IncompleteRead(b'foo',10)
                bad.read=interrupted
                return bad
            return io.BytesIO(rss([('Other notice','good-item',stamp.isoformat())]))
        with patch.object(sys,'argv',self.cli), patch.object(daily,'build_opener') as op, \
             patch.object(daily,'load_sources',return_value=[self.feed,other]),\
             patch.object(daily,'market_news',return_value=([],[self.base])),redirect_stdout(io.StringIO()):
            op.return_value.open.side_effect=reply
            try:
                daily.main()
            except IncompleteRead:
                self.fail('两个订阅中一个响应中断，整个日采集未能完成')
        result=json.loads((self.d/'status.json').read_text(encoding='utf-8'))
        self.assertEqual(result['matched'],1)
        self.assertIn("failed",[v["state"] for v in result["checks"]])

    def test_08_bad_date_with_good_links(self):
        """前后两天均有发布时间，中间一条贸易消息日期不清，不宜判为无匹配。"""
        xml=rss([('Port news','y','2026-12-01T11:00:00+08:00'),('Port closure','missing',''),
                 ('Trade','z','2026-12-03T10:00:00+08:00')])
        with patch.object(daily,'build_opener') as op:
            op.return_value.open.return_value=io.BytesIO(xml)
            check,items=daily.fetch_source(self.feed,day)
        result=daily.publish_market_checks(self.d,day,items,[self.base],{}, {'sg':[check]})['markets'][0]
        self.assertNotEqual(result['state'],'checked_no_match',f"存在日期不明的贸易候选 {check.uncertain_dates} 条，仍标为无匹配")

    def test_09_market_report_single_source(self):
        """仅订阅有结果时，市场记录与终端提示的数量要一致。"""
        def feeds(source,_):
            if source.id==self.feed.id:
                row=daily.Notice(source,'Port Closure','','https://example.test/port',stamp)
                return daily.Check(source.id,source.label,source.region,'checked'),[row]
            return daily.Check(source.id,source.label,source.region,'failed'),[]
        log=io.StringIO()
        with patch.object(sys,'argv',self.cli+['--market-scan-only']),patch.object(daily,'market_news',return_value=([],[self.base])),\
             patch.object(daily,'load_sources',return_value=[self.feed]),patch.object(daily,'fetch_source',side_effect=feeds),redirect_stdout(log):
            daily.main()
        report=json.loads((self.d/'market-checks'/f'{day}.json').read_text(encoding='utf-8'))
        self.assertFalse(report['markets'][0]['found']==1 and '原文 0 条' in log.getvalue(),'文件有 1 条，终端却显示 '+log.getvalue().strip())

if __name__ == '__main__':
    unittest.main(verbosity=2)
