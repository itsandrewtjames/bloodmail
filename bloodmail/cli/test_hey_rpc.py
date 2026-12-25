"""Exercise HEY RPC with a private synthetic executable and provider build."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest

STUB = r'''
namespace mailcli
struct RpcSession {serving:bool=false}
fn rpc_drain(mut session:RpcSession) -> bool {true}
fn rpc_cleanup(session:RpcSession) {}
fn rpc_idle(mut session:RpcSession) -> bool {true}
fn ar_begin(mut session:RpcSession,value:std.json.Value) -> Option<RpcReply> {.None}
fn ar_collect(mut session:RpcSession,eof:bool) -> bool {true}
fn rpc_dispatch(mut session:RpcSession,method:str,params:str) -> RpcResult needs {std.sys.Fs,std.sys.Env,std.sys.Process,std.sys.Clock,std.sys.Random} {rpc_hey(method,params)}
fn safe_arg(s:str,limit:u64) -> bool {
    if s.len()>limit {return false}
    for i in 0..s.len() {if s.byte(i)<32 || s.byte(i)==127 {return false}}
    true
}
fn hey_profile_account() -> Option<str> needs {std.sys.Fs,std.sys.Env} {
    let .Some(s)=std.sys.Env.var("BLOODMAIL_HEY_TEST_ACCOUNT") else {return .None}
    .Some(s)
}
fn email_valid(s:str) -> bool {s.contains("@")}
fn job_directory() -> Option<str> needs {std.sys.Env} {.None}
fn remove_file(s:str) needs {std.sys.Fs} {try {std.sys.Fs.remove(s)?} catch {_=>{}}}
fn lower(s:str) -> str {std.text.ascii_lower_str(s.clone())}
pub fn main() -> u8 {
    provide {std.sys.Host,OAuthSocket} {
        let args=std.os.args()
        rpc_call(mut RpcSession {},if args.len()>0 {args[0]} else {""},true)
    }
}
'''

FAKE = r'''#!/usr/bin/python3
import json, os, sys, time
from pathlib import Path
root=Path(__file__).resolve().parent
a=sys.argv[1:]
body=sys.stdin.read() if a and a[0] in ('compose','reply') and '--help' not in a or a[:2]==['draft','edit'] and '--help' not in a else ''
with (root/'calls.jsonl').open('a') as f:
    f.write(json.dumps({'args':a,'body':body,'pid':os.getpid(),'leaked':any(k.startswith('BLOODMAIL_') for k in os.environ)})+'\n')
if '--help' in a:
    print('--draft --attach <PATH> Read body from stdin')
    sys.exit()
if a[:2]==['accounts','list']:
    data=[{'id':'all','email':''},{'id':1,'email':'other@example.org' if (root/'mismatch').exists() else 'owner@example.org'}]
elif a[:2]==['auth','status']:
    data={'authenticated':True,'expired':False}
elif a[:2]==['auth','login']:
    if (root/'slow-login').exists(): time.sleep(30)
    data={}
elif a[:2]==['auth','logout']:
    data={}
elif a[0]=='labels':
    data=[{'id':71,'name':'Projects'}]
elif a[0]=='box':
    data={'kind':'imbox','postings':[{'id':12,'app_url':'https://app.hey.com/topics/34',
        'creator':{'name':'Ada','email_address':'ada@example.org'},'name':'Hello',
        'created_at':'2026-01-01T12:00:00Z','seen':False}], 'next_page':None}
elif a[0]=='search':
    data=[{'id':13,'topic_id':35,'subject':'Second','messages':[
        {'creator':{'name':'Bea','email_address':'bea@example.org'},'created_at':'2026-01-02'}]}] if '--page' not in a else []
elif a[:2]==['draft','list']:
    print(json.dumps({'ok':True,'data':[{'id':81,'subject':'Draft subject'}],'meta':{'next_page':None}}))
    sys.exit()
elif a[:3]==['draft','show','81']:
    data={'id':81,'subject':'Draft subject','body':'Draft body','to':['to@example.org']}
elif a[:2]==['threads','34']:
    if (root/'html-thread').exists():
        if '--html' in a and (root/'unsupported-html').exists():
            print('unknown flag: --html',file=sys.stderr);sys.exit(1)
        if '--allow-partial' in a and (root/'unsupported-partial').exists():
            print('unknown flag: --allow-partial',file=sys.stderr);sys.exit(1)
        if '--html' in a:
            print('<!doctype html><html><body>Rendered</body></html>');sys.exit()
    data=[{'body':' First '},{'body':'Second'}]
elif a[:2]==['draft','edit']:
    data={'id':81}
elif a[0] in ('compose','reply'):
    data={'id':82} if '--draft' in a else {}
elif a[0] in ('seen','unseen','trash','spam','move'):
    data={}
else:
    print(json.dumps({'ok':False}));sys.exit()
print(json.dumps({'ok':not ((root/'reject').exists() and a[0] in ('seen','unseen','trash','spam','move','compose','reply')),'data':data}))
'''


class HeyRpcTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp=tempfile.TemporaryDirectory(prefix="bloodmail-hey-rpc-")
        cls.addClassCleanup(cls.temp.cleanup)
        cls.root=Path(cls.temp.name)
        here=Path(__file__).resolve().parent
        provider=cls.root/'providers'
        provider.mkdir()
        for p in (here.parent/'providers').glob('*.blood'):
            if p.is_file(): shutil.copy2(p,provider/p.name)
        shutil.copy2(here.parent/'providers'/'bloodmail-provider',provider/'bloodmail-provider')
        subprocess.run(['blood','build','--release','-o','bloodmail-provider.bin'],cwd=provider,check=True,capture_output=True)
        cli=cls.root/'cli'
        cli.mkdir()
        for name in ('hey_rpc.blood','hey_rpc_login.blood','process_tree.blood','rpc.blood','query_json.blood','auth_socket.blood'):
            shutil.copy2(here/name,cli/name)
        chrono=(here/'chronology.blood').read_text().split('fn chronological_message_stamp')[0]
        (cli/'chronology.blood').write_text(chrono)
        cache=(here/'rpc_cache.blood').read_text()
        (cli/'cache.blood').write_text('namespace mailcli\n'+cache[cache.index('fn rpc_cache_kind'):cache.index('fn rpc_cache_file')])
        shutil.copy2(here/'package.blood',cli/'package.blood')
        (cli/'stub.blood').write_text(STUB)
        subprocess.run(['blood','build','mailcli.main','-o','fixture'],cwd=cli,check=True)
        cls.binary=cli/'fixture'
        cls.bin=cls.root/'bin'
        cls.bin.mkdir()
        (cls.bin/'hey').write_text(FAKE)
        (cls.bin/'hey').chmod(0o755)
        cls.data=cls.root/'private'
        cls.data.mkdir(mode=0o700)
        cls.env={'PATH':str(cls.bin)+':/usr/bin:/bin','HOME':str(cls.root),
            'BLOODMAIL_ROOT':str(cls.root),'BLOODMAIL_DIR':str(cls.data),
            'BLOODMAIL_HEY_TEST_ACCOUNT':'owner@example.org',
            'LD_LIBRARY_PATH':os.environ.get('LD_LIBRARY_PATH','')}

    def setUp(self):
        for name in ('calls.jsonl','mismatch','reject','slow-login','html-thread',
                     'unsupported-html','unsupported-partial'):
            (self.bin/name).unlink(missing_ok=True)

    def call(self,method,params=None,env=None):
        p=subprocess.run([self.binary,method],input=json.dumps(params or {}),text=True,
                         capture_output=True,env=env or self.env,timeout=20)
        return json.loads(p.stdout)

    def result(self,method,params=None):
        reply=self.call(method,params)
        self.assertTrue(reply['ok'],reply)
        return reply['result']

    def calls(self):
        path=self.bin/'calls.jsonl'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def test_discovery_and_bound_identity(self):
        self.assertEqual(self.result('hey.probe')['program'],str(self.bin/'hey'))
        self.assertTrue(self.result('hey.status')['authenticated'])
        self.assertEqual(self.result('hey.profile')['email'],'owner@example.org')
        self.assertTrue(self.result('hey.sendAs')[0]['isPrimary'])
        self.assertEqual(self.result('hey.labels')[0]['id'],'71')
        (self.bin/'mismatch').touch()
        self.assertFalse(self.call('hey.list')['ok'])
        self.assertFalse(any(c['args'][0]=='box' for c in self.calls()))
        self.assertFalse(any(c['leaked'] for c in self.calls()))

    def test_listing_reads_and_pagination(self):
        page=self.result('hey.list',{'query':'box:imbox unseen','pageSize':1})
        self.assertEqual(page['ids'],['12:34'])
        self.assertIn('UNREAD',page['messages'][0]['labelIds'])
        self.assertEqual(page['messages'][0]['internalDate'],'1767268800000')
        self.assertEqual(self.result('hey.list',{'query':'drafts:'})['ids'],['draft:81'])
        search=self.result('hey.list',{'query':'search:invoice'})
        self.assertEqual(search['ids'],['13:35'])
        self.assertEqual(search['nextPageToken'],'0|2')
        self.assertEqual(self.result('hey.list',{'query':'search:invoice','pageToken':'0|2'})['ids'],[])
        import base64
        message=self.result('hey.read',{'id':'12:34'})
        encoded=message['payload']['body']['data']
        self.assertEqual(base64.urlsafe_b64decode(encoded+'='*(-len(encoded)%4)).decode(),
                         'First\n\n───\n\nSecond')
        self.assertIn('DRAFT',self.result('hey.read',{'id':'draft:81'})['labelIds'])

    def test_mutations_validate_before_provider_and_never_pass_body_in_argv(self):
        for method,params in [('hey.act',{'verb':'trash','ids':['12:34','--help']}),
            ('hey.send',{'body':'private','replyTo':'12','to':'a@example.org'}),
            ('hey.list',{'query':'search:--help'}),('hey.read',{'id':'12:--help'}),
            ('hey.status',{'program':'/bin/sh'}),('hey.saveDraft',{'body':'x','draftId':'evil'})]:
            self.assertFalse(self.call(method,params)['ok'])
        self.assertFalse((self.bin/'calls.jsonl').exists())
        self.assertTrue(self.result('hey.act',{'verb':'untrash','ids':['12:34','12:34']})['ok'])
        self.assertEqual(self.calls()[-1]['args'],['move','12','--to','imbox','--json'])
        self.assertTrue(self.result('hey.send',{'to':'a@example.org','subject':'Hi','body':'private body'})['ok'])
        call=self.calls()[-1]
        self.assertEqual(call['body'],'private body')
        self.assertNotIn('private body',call['args'])
        self.assertEqual(self.result('hey.saveDraft',{'body':'Draft','draftId':'draft:81'})['id'],'draft:81')
        self.assertFalse(any(c['leaked'] for c in self.calls()))

    def test_html_and_read_only_flag_negotiation(self):
        (self.bin/'html-thread').touch()
        message=self.result('hey.read',{'id':'12:34'})
        self.assertEqual(message['payload']['mimeType'],'text/html')
        (self.bin/'unsupported-html').touch()
        (self.bin/'unsupported-partial').touch()
        message=self.result('hey.read',{'id':'12:34'})
        self.assertEqual(message['payload']['mimeType'],'text/plain')
        calls=[c['args'] for c in self.calls() if c['args'][0]=='threads']
        self.assertEqual(len(calls),4)
        self.assertNotIn('--html',calls[-1])
        self.assertNotIn('--allow-partial',calls[-1])

    def test_rejection_does_not_retry(self):
        (self.bin/'reject').touch()
        self.assertFalse(self.call('hey.act',{'verb':'spam','ids':['12:34']})['ok'])
        self.assertEqual(sum(c['args'][0]=='spam' for c in self.calls()),1)

    def test_login_completion_and_cancellation(self):
        self.assertTrue(self.result('hey.loginStart')['running'])
        for _ in range(100):
            result=self.result('hey.loginPoll')
            if not result['running']: break
            time.sleep(.05)
        self.assertEqual(result,{'running':False,'ok':True})
        (self.bin/'calls.jsonl').unlink(missing_ok=True)
        (self.bin/'slow-login').touch()
        self.assertTrue(self.result('hey.loginStart')['running'])
        for _ in range(100):
            if any(c['args'][:2]==['auth','login'] for c in self.calls()): break
            time.sleep(.02)
        else:
            self.fail('synthetic login did not start')
        self.assertEqual(self.result('hey.loginCancel'),{'running':False})
        self.assertEqual(self.result('hey.loginPoll'),{'running':False})
        pid=next(c['pid'] for c in self.calls() if c['args'][:2]==['auth','login'])
        status=Path(f'/proc/{pid}/status')
        if status.exists():
            self.assertIn('State:\tZ',status.read_text())


if __name__=='__main__':
    unittest.main()
