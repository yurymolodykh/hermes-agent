import asyncio
import logging
import socket
import tempfile
from pathlib import Path
from unittest.mock import patch

from gateway.run_inbound_transcription import GatewayInboundTranscriptionMixin
import tools.transcription_tools as t
import tools.transcription_cloud as cloud
import tools.transcription_chunking as chunk

_socket = socket.socket
def safe_socket(family=socket.AF_INET, *args, **kwargs):
    if family != socket.AF_UNIX: raise AssertionError('network prohibited')
    return _socket(family, *args, **kwargs)
socket.socket = safe_socket
class Capture(logging.Handler):
    def __init__(self): super().__init__(); self.lines=[]
    def emit(self, record): self.lines.append(record.getMessage())
class Gateway(GatewayInboundTranscriptionMixin):
    def _untranscribed_audio_note(self, path): return 'failure'
cap=Capture(); log=logging.getLogger('gateway.run'); log.addHandler(cap); log.setLevel(logging.INFO)
gateway=Gateway()

def run(fn, fallback):
    cap.lines.clear()
    result=asyncio.run(gateway._transcribe_one_clip('synthetic.wav', fn, fallback))
    lines=[x for x in cap.lines if x.startswith('voice_trace ')]
    ids={x.split('input_id=')[1].split()[0] for x in lines}
    assert len(ids)==1 and sum('event=final ' in x for x in lines)==1, lines
    return result, lines

def wrapped():
    return t._voice_call('groq','configured',lambda: cloud._transcribe_groq('synthetic.wav','whisper-large-v3'))
no_fallback=lambda p: {'success':False}
with patch.object(t,'_resolve_provider_key',return_value=''):
    result, lines=run(lambda *a: wrapped(), no_fallback)
    assert any("'kind': 'refusal'" in x and "'reason': 'missing_key'" in x and "'outcome': 'refused'" in x for x in lines), lines
    assert not any("'kind': 'attempt'" in x for x in lines)
    print('PRECALL:',*lines,sep='\n')

class Broken:
    def create(self, **kw): raise RuntimeError('synthetic provider error')
class Client:
    audio=type('Audio',(),{'transcriptions':Broken()})()
def fake_client(api_key,base_url,file_path,label,call):
    try: return call(Client())
    except RuntimeError: return {'success':False,'error':'synthetic','transcript':''}
with tempfile.TemporaryDirectory() as tmp:
    audio=Path(tmp)/'audio.wav'; audio.write_bytes(b'synthetic')
    with patch.object(t,'_resolve_provider_key',return_value='synthetic'), patch.object(t,'_resolve_stt_language',return_value=None), patch.object(t,'_HAS_OPENAI',True), patch.object(cloud,'_with_openai_client',fake_client):
        result, lines=run(lambda *a: t._voice_call('groq','configured',lambda: cloud._transcribe_groq(str(audio),'whisper-large-v3')),no_fallback)
        assert any("'kind': 'attempt'" in x and "'reason': 'provider_error'" in x and "'outcome': 'error'" in x for x in lines), lines
        print('PROVIDER:',*lines,sep='\n')

    compact=Path(tmp)/'compact'; compact.write_bytes(b'1234567890')
    def dispatch(part):
        return t._voice_call('groq','configured',lambda: (t._voice_mark(True,'provider_call') or {'success':True,'transcript':'hello','provider':'groq'}))
    def segmented(*a):
        return chunk.transcribe_oversized(str(audio),(1,None),dispatch)
    with patch.object(chunk,'_find_ffmpeg_binary',return_value='fake'), patch.object(chunk,'_transcode_audio_for_stt',return_value=(str(compact),None)), patch.object(chunk,'_probe_audio_duration',return_value=10), patch.object(chunk,'_silence_midpoints',return_value=[]), patch.object(chunk,'_split',return_value=['part1','part2']):
        result, lines=run(segmented,no_fallback)
        assert result[0]=='hello hello', result
        assert sum("'kind': 'segment'" in x for x in lines)==2
        assert sum("'kind': 'attempt'" in x and "'outcome': 'success'" in x for x in lines)==2
        assert all('winner=groq' in x for x in lines), lines
        print('SEGMENTS:',*lines,sep='\n')

result, lines=run(lambda *a: {'success':True,'provider':'selected','transcript':'answer'},no_fallback)
assert result[0]=='answer' and 'winner=selected' in lines[-1] and 'outcome=success' in lines[-1]
print('SELECTED:',*lines,sep='\n')
def refused(*a):
    t._voice_event('refusal', outcome='refused', reason='disabled')
    return {'success':False, 'error':'disabled'}
def failed_fallback(*a):
    t._voice_event('refusal', outcome='refused', reason='fallback_unavailable')
    return {'success':False}
result, lines=run(refused,failed_fallback)
assert 'reason=disabled' in lines[-1] and 'outcome=error' in lines[-1], lines
print('DISABLED/FALLBACK:',*lines,sep='\n')
def exploding(*a): raise RuntimeError('synthetic')
cap.lines.clear()
try: asyncio.run(gateway._transcribe_one_clip('synthetic.wav',exploding,no_fallback))
except RuntimeError: pass
else: raise AssertionError('exception not propagated')
lines=[x for x in cap.lines if x.startswith('voice_trace ')]
assert len(lines)==1 and 'event=final' in lines[0] and 'reason=unknown' in lines[0], lines
print('EXCEPTION:',*lines,sep='\n')
import gateway.run as gateway_run
from types import SimpleNamespace
from unittest.mock import AsyncMock
gateway.config=SimpleNamespace(stt_enabled=False)
cap.lines.clear(); memo={}
with patch.object(gateway_run,'_probe_audio_duration',AsyncMock(return_value=None)):
    first=asyncio.run(gateway._enrich_message_with_transcription('', ['disabled.wav'],memo))
    second=asyncio.run(gateway._enrich_message_with_transcription('', ['disabled.wav'],memo))
assert first==second
lines=[x for x in cap.lines if x.startswith('voice_trace ')]
assert len(lines)==2 and sum('event=final ' in x for x in lines)==1 and all('reason=disabled' in x for x in lines), lines
print('DISABLED MEMO:',*lines,sep='\n')
def configured_failure(*a):
    t._voice_event('attempt',provider='first',role='configured',outcome='error',reason='provider_error')
    return {'success':False,'error':'synthetic'}
def successful_fallback(*a):
    t._voice_event('attempt',provider='local',role='fallback',outcome='success',reason='returned_success')
    return {'success':True,'provider':'local','transcript':'selected fallback'}
result, lines=run(configured_failure,successful_fallback)
assert result[0]=='selected fallback' and all('winner=local' in x for x in lines) and 'outcome=success' in lines[-1], lines
print('FALLBACK WINNER:',*lines,sep='\n')
import tools.transcription_command as command
import agent.transcription_registry as registry
import hermes_cli.plugins as plugins
class Plugin:
    def is_available(self): return True
    def transcribe(self,*a,**kw): return {'success':False,'error':'synthetic returned error'}
with patch.object(registry,'get_provider',return_value=Plugin()), patch.object(plugins,'_ensure_plugins_discovered'):
    def plugin_call(*a):
        return t._voice_call('synthetic','configured',lambda: command._dispatch_to_plugin_provider('synthetic.wav','synthetic',{}))
    result, lines=run(plugin_call,no_fallback)
    assert any("'kind': 'attempt'" in x and "'outcome': 'error'" in x and "'reason': 'provider_error'" in x for x in lines),lines
    assert 'reason=provider_error' in lines[-1] and 'winner=unknown' in lines[-1], lines
    print('RETURNED ERROR:',*lines,sep='\n')
event=SimpleNamespace()
gateway._should_echo_stt_transcripts=lambda: True
gateway._echo_stt_transcripts=AsyncMock()
async def echo_twice():
    await gateway._echo_pending_stt_transcripts_once(event,object(),object(),['one'])
    await gateway._echo_pending_stt_transcripts_once(event,object(),object(),['one'])
asyncio.run(echo_twice())
calls=gateway._echo_stt_transcripts.await_args_list
assert [c.args[2] for c in calls] == [['one'], []], calls
print('ECHO: first=[one], second=[], no duplicated transcript')
result, lines=run(lambda *a: t._voice_call('groq','configured',lambda: (t._voice_mark(True,'provider_call') or {'success':True,'provider':'groq','transcript':''})),no_fallback)
assert result[0] is None and 'outcome=error reason=empty_transcript winner=unknown' in lines[-1], lines
print('EMPTY:',*lines,sep='\n')

gateway.config=SimpleNamespace(stt_enabled=True)
gateway._pending_event_audio_paths=lambda event: ['synthetic.wav']
gateway._echo_stt_transcripts=AsyncMock()
event=SimpleNamespace(text='')
cap.lines.clear()
def route(*a):
    return t._voice_call('groq','configured',lambda: (t._voice_mark(True,'provider_call') or {'success':True,'provider':'groq','transcript':'correlated'}))
async def full_path():
    first=await gateway._transcribe_pending_audio_event_once(event)
    await gateway._echo_pending_stt_transcripts_once(event,object(),object(),first[1])
    second=await gateway._transcribe_pending_audio_event_once(event)
    await gateway._echo_pending_stt_transcripts_once(event,object(),object(),second[1])
    return first,second
with patch.object(t,'transcribe_audio',route), patch.object(t,'transcribe_audio_local_fallback',no_fallback):
    first,second=asyncio.run(full_path())
lines=[x for x in cap.lines if x.startswith('voice_trace ')]
ids={x.split('input_id=')[1].split()[0] for x in lines}
assert len(ids)==1 and 'unknown' not in ids, lines
assert sum('event=final ' in x for x in lines)==1 and sum('event=local_echo ' in x for x in lines)==1, lines
assert any('event=final outcome=success reason=returned_success winner=groq' in x for x in lines),lines
assert any("'kind': 'attempt'" in x and "'reason': 'returned_success'" in x for x in lines),lines
assert first==second and [c.args[2] for c in gateway._echo_stt_transcripts.await_args_list]==[['correlated'],[]]
print('CORRELATED PATH:',*lines,sep='\n')
print('ALL PASS')
