# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Yarumin
import sys,tempfile,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from bridge import Bridge
class Fake:
 def __init__(self):self.sent=[];self.n=1000
 def call(self,m,p=None,timeout=35):
  if m=='getMe':return {'id':999,'username':'bot','can_connect_to_business':True}
  if m=='sendMessage':self.n+=1;self.sent.append(p);return {'message_id':self.n}
  return {'message_id':1}
 def call_multipart(self,*a,**k):self.n+=1;return {'message_id':self.n}
 def download(self,p,d,m):d.write_bytes(b'x');return 1
class DeliveryMatrix(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.api=Fake();self.b=Bridge(Path(self.tmp.name),api=self.api);self.b.set_owner(111,notify=False)
  self.b.process_business_connection({'id':'biz','user':{'id':111},'is_enabled':True,'rights':{'can_reply':True}})
 def tearDown(self):self.tmp.cleanup()
 def upd(self,i):
  return {'update_id':i,'business_message':{'message_id':i,'date':100+i,'text':'سلام','business_connection_id':'biz','from':{'id':333,'first_name':'C'},'chat':{'id':333,'type':'private'}}}
 def test_all_behaviour_delivery_combinations(self):
  i=1
  for behavior in ('silent','smart','active'):
   for delivery in ('direct','draft'):
    self.b.update_config(lambda c,b=behavior,d=delivery:(c.__setitem__('business_mode',b),c.__setitem__('business_delivery',d),c.__setitem__('business_chats',{})))
    result=self.b.process_update(self.upd(i));i+=1
    if behavior=='silent':
     self.assertEqual(result,'business_silent');continue
    self.assertEqual(result,'queued_business')
    rec=self.b.pending()['records'][-1]
    self.assertEqual((rec['business_mode'],rec['business_delivery']),(behavior,delivery))
    if delivery=='draft':
     with self.assertRaises(ValueError):self.b.send_record(rec['id'],'پاسخ')
     self.assertTrue(self.b.create_draft(rec['id'],'پاسخ')['ok'])
    else:
     self.assertTrue(self.b.send_record(rec['id'],'پاسخ')['ok'])
 def test_panel_explains_selected_private_scope(self):
  text,markup=self.b._selected_view()
  self.assertIn('چت‌های منتخب',text);self.assertIn('Chat Automation/Business:',text);self.assertIn('🟢 متصل',text);self.assertNotIn('رفتار یعنی',text);self.assertNotIn('تحویل یعنی',text)
  buttons=[b['text'] for row in markup['inline_keyboard'] for b in row]
  self.assertTrue(any('رفتار:' in x for x in buttons))
  self.assertTrue(any('تحویل:' in x for x in buttons))
  panel=[b['callback_data'] for row in self.b.panel_markup()['inline_keyboard'] for b in row]
  self.assertIn('ctl:selected',panel);self.assertNotIn('ctl:mode:smart',panel)
if __name__=='__main__':unittest.main()
class DecisionHint(unittest.TestCase):
 def test_hints(self):
  cases=[({'tier':'business_private','business_mode':'smart'},'قیمت چنده؟','reply:substantive'),({'tier':'business_private','business_mode':'smart','owner_recently_active_seconds':5},'سلام','silence_or_react:owner_recent'),({'tier':'group_public','group_mode':'ambient','trigger':'ambient_untriggered'},'آره','silence_or_react:short_ambient'),({'tier':'group_public','group_mode':'active','trigger':'active'},'آره','reply_or_react_unless_certain_no_action:active')]
  for rec,text,exp in cases:self.assertEqual(Bridge._decision_hint(rec,text),exp)
 def test_hint_precedence_and_ambient_vocabulary(self):
  # Owner silence > draft > behaviour > mode; ambient trigger as queued.
  self.assertEqual(Bridge._decision_hint({'tier':'group_public','group_mode':'active','trigger':'mention','owner_directives':[{'text':'stay silent'}]},'سلام'),'silence:owner_directive')
  self.assertEqual(Bridge._decision_hint({'tier':'business_private','business_mode':'active','business_delivery':'draft'},'سلام'),'draft:delivery')
  self.assertEqual(Bridge._decision_hint({'tier':'group_public','group_mode':'ambient','trigger':'ambient','ambient_untriggered':True},'آره'),'silence_or_react:short_ambient')
  self.assertEqual(Bridge._decision_hint({'tier':'business_private','business_mode':'smart','mode':'hostile'},'چی'),'reply:mode')
 def test_affection_wrapped_mockery_is_banter(self):
  self.assertEqual(Bridge.classify_mode('عزیزم مسخره‌ای 😂'),'banter')
  self.assertEqual(Bridge.classify_mode('عزیزم 😂'),'intimate')
class ContextPanel(unittest.TestCase):
 def test_group_topics_shown_as_one_context(self):
  import tempfile
  from bridge import Bridge
  with tempfile.TemporaryDirectory() as tmp:
   b=Bridge(Path(tmp),api=Fake());b.set_owner(111,notify=False)
   for thread in (10,20):b.add_context(-1001,{'from_name':'A','role':'ordinary','text':'سلام','message_id':thread},surface='group_public',thread_id=thread)
   text,markup=b._contexts_view();buttons=[x['callback_data'] for r in markup['inline_keyboard'] for x in r]
   self.assertEqual(buttons.count('ctxclear:group_public:-1001'),1);self.assertNotIn('ctxclear:group_public:-1001:10',buttons)
class OwnerDirectiveSilence(unittest.TestCase):
 def test_mention_reply_nonowner_can_ack_silence(self):
  import tempfile,json
  with tempfile.TemporaryDirectory() as tmp:
   b=Bridge(Path(tmp),api=Fake());b.set_owner(111,notify=False)
   rec={'id':'1:2','tier':'group_public','chat_id':-1,'sender_role':'ordinary','trigger':'reply','owner_directives':[{'scope':'chat','text':'فقط به خودم جواب بده و به بقیه نه پیام بده نه ری‌اکشن'}]}
   q=b.queue_path();q.parent.mkdir(parents=True,exist_ok=True);q.write_text(json.dumps(rec,ensure_ascii=False)+'\n')
   b.ack(q.stat().st_size,['1:2'],reason='owner_directive_silence')
   self.assertEqual(b.pending()['records'],[])
class CompressionQuality(unittest.TestCase):
 def test_light_full_context_and_lossless_json(self):
  import tempfile,json,io,contextlib
  from bridge import print_json
  with tempfile.TemporaryDirectory() as tmp:
   b=Bridge(Path(tmp),api=Fake())
   for i in range(20):b.add_context(-1,{'from_name':'A','role':'ordinary','text':f'پیام {i} درباره موضوع مهم','message_id':i},surface='group_public')
   self.assertLessEqual(len(b.context_package(-1,'group_public',query='سلام')),8)
   self.assertGreater(len(b.context_package(-1,'group_public',query='اون موضوع چی شد؟')),8)
   self.assertGreater(len(b.context_package(-1,'group_public',query='ادامه دعوا رو بگو')),8)
   data={'text':'سلام','context':[{'text':'x'}]};buf=io.StringIO()
   with contextlib.redirect_stdout(buf):print_json(data)
   self.assertEqual(json.loads(buf.getvalue()),data)
   self.assertNotIn('\n ',buf.getvalue())
class OwnerPriorityRegression(unittest.TestCase):
 def test_owner_directed_insult_sequence_flag(self):
  import tempfile
  with tempfile.TemporaryDirectory() as tmp:
   b=Bridge(Path(tmp),api=Fake());b.set_owner(111,notify=False)
   rec=b.make_record({'update_id':1},{'message_id':1,'chat':{'id':-1,'type':'supergroup'},'from':{'id':111,'first_name':'Y'},'text':'شخص نمونه رو تگ کن و توی چندین پیام فحش رگباری بهش بده'},'group_public')
   self.assertTrue(rec['owner_directed_banter']);self.assertEqual(rec['mode'],'hostile')
 def test_group_clear_removes_all_topics(self):
  import tempfile,json
  with tempfile.TemporaryDirectory() as tmp:
   b=Bridge(Path(tmp),api=Fake());b.add_context(-1,{'text':'a'},surface='group_public',thread_id=1);b.add_context(-1,{'text':'b'},surface='group_public',thread_id=2)
   self.assertEqual(b.clear_context('group_public',-1)['remaining_entries'],0)
class OwnerNoticeMedia(unittest.TestCase):
 def test_single_photo_native_and_album_exact_caption(self):
  import tempfile,json
  from pathlib import Path
  class Rec(Fake):
   def __init__(self):super().__init__();self.multi=[];self.groups=[]
   def call_multipart(self,m,f,field,path):self.multi.append((m,f,field,path));return {'message_id':42}
   def call_multipart_files(self,m,f,uploads):self.groups.append((m,f,uploads));return [{'message_id':43},{'message_id':44},{'message_id':45}]
  (Path.home()/'workspace').mkdir(parents=True,exist_ok=True)
  with tempfile.TemporaryDirectory(dir=Path.home()/'workspace') as tmp:
   api=Rec();b=Bridge(Path(tmp),api=api);b.set_owner(111,notify=False)
   photos=[]
   for i in range(3):
    p=Path(tmp)/f'p{i}.jpg';p.write_bytes(b'\xff\xd8\xff');photos.append(p)
   b.send_owner('کپشن دقیق',file_path=photos[0])
   self.assertEqual(api.multi[0][0],'sendPhoto')
   self.assertEqual(api.multi[0][1]['caption'],'کپشن دقیق')
   b.send_owner('کپشن آلبوم',file_paths=photos)
   media=json.loads(api.groups[0][1]['media'])
   self.assertEqual([x['type'] for x in media],['photo']*3)
   self.assertEqual(media[0]['caption'],'کپشن آلبوم')
   self.assertNotIn('caption',media[1])
