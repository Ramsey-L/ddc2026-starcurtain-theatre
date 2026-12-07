"""Offline tests with the existing receiver; no device contact."""
import contextlib
import io
import json
import sys
import tempfile
import types
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

import numpy as np
import dog_audio
import show_client
import test_regression as regression

ROOT = Path(__file__).resolve().parent


class MediaTests(unittest.TestCase):
    def test_pcm_contract_and_audio_levels(self):
        for name, rate, channels, duration in [
            ('theatre_show',32000,2,204),('theatre_instrumental',32000,2,204),
            ('theatre_dog_16k',16000,1,204),('preview_40s',32000,2,40)]:
            with wave.open(str(ROOT/'music'/f'{name}.wav'),'rb') as audio:
                self.assertEqual((audio.getframerate(),audio.getnchannels(),audio.getsampwidth()),(rate,channels,2))
                self.assertEqual(audio.getnframes(),rate*duration)
                data=np.frombuffer(audio.readframes(audio.getnframes()),dtype='<i2').astype(float)
                self.assertLess(np.max(np.abs(data)),32767)
                self.assertGreater(np.sqrt(np.mean(data**2)),100)

    def test_music_ducked_at_speech(self):
        def segment(name):
            with wave.open(str(ROOT/'music'/name),'rb') as audio:
                audio.setpos(4*32000)
                return np.frombuffer(audio.readframes(32000),dtype='<i2').astype(float)
        ratio=np.linalg.norm(segment('theatre_show.wav'))/np.linalg.norm(segment('theatre_instrumental.wav'))
        self.assertAlmostEqual(ratio,.28,places=3)

    def test_all_actions_have_gap_before_next_cue(self):
        cues=show_client.load_profile('theatre')['cues']
        for current,following in zip(cues,cues[1:]):
            self.assertLessEqual(current['at_s']+current['request']['timeout_ms']/1000,following['at_s']+.5)

    def test_audio_helper_preview_has_no_ros_import(self):
        for operation in ('chat-query','chat-disable','chat-restore','pcm'):
            with patch.object(sys,'argv',['dog_audio.py',operation]), patch.object(dog_audio,'check_device',side_effect=AssertionError()), contextlib.redirect_stdout(io.StringIO()) as out:
                dog_audio.main()
            self.assertFalse(json.loads(out.getvalue())['execute'])


class SpeechIntegrationTests(regression.LocalhostTests):
    def test_speech_uses_existing_receiver_then_dance(self):
        source=show_client.load_profile('theatre')['cues']
        speech=next(c for c in source if c['request']['nodes'][0]['action']=='speak')
        dance=next(c for c in source if c['request']['nodes'][0]['action']=='perform')
        speech['at_s'],dance['at_s']=0,.35
        self.show.profile['cues']=[speech,dance]
        with contextlib.redirect_stdout(io.StringIO()):
            self.show.run(regression.SimulatedAudio(),duration=.65)
        self.assertEqual(self.robot.calls,['stand','speak','perform','lie_down'])


class ChatTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.path=Path(self.tmp.name)/'chat.json'
        self.enabled=True
        self.changes=[]
        self.modules=patch.dict(sys.modules,{'speech_msgs.srv':types.SimpleNamespace(
            SpeechControl=types.SimpleNamespace(Request=types.SimpleNamespace))})
        self.modules.start()
        self.identity=patch.object(dog_audio,'device_id',return_value='robot-test')
        self.identity.start()
        def call(request):
            if request.request_type==4:
                self.assertTrue(self.path.exists())
                self.enabled=request.enable
                self.changes.append(request.enable)
            result=types.SimpleNamespace(success=True,chat_function_status=self.enabled)
            return types.SimpleNamespace(done=lambda:True,result=lambda:result)
        self.node=types.SimpleNamespace(create_client=lambda *a:types.SimpleNamespace(
            wait_for_service=lambda **k:True,call_async=call))
        self.ros=types.SimpleNamespace(spin_until_future_complete=lambda *a,**k:None)

    def tearDown(self):
        self.modules.stop()
        self.identity.stop()
        self.tmp.cleanup()

    def run_operation(self,mode):
        with contextlib.redirect_stdout(io.StringIO()):
            dog_audio.chat(self.node,self.ros,mode,self.path)

    def test_disable_saves_then_restore_original(self):
        self.run_operation('disable')
        self.assertFalse(self.enabled)
        self.assertTrue(json.loads(self.path.read_text())['chat_enabled'])
        self.run_operation('restore')
        self.assertTrue(self.enabled)
        self.assertFalse(self.path.exists())

    def test_already_disabled_remains_disabled_on_restore(self):
        self.enabled=False
        self.run_operation('disable')
        self.run_operation('restore')
        self.assertFalse(self.enabled)

    def test_repeat_disable_preserves_original_snapshot(self):
        self.run_operation('disable')
        original=self.path.read_bytes()
        with self.assertRaises(FileExistsError):
            self.run_operation('disable')
        self.assertEqual(self.path.read_bytes(),original)
        self.assertEqual(self.changes,[False])

    def test_query_is_read_only(self):
        self.run_operation('query')
        self.assertEqual(self.changes,[])
        self.assertFalse(self.path.exists())

    def test_successful_restore_recovery_is_idempotent(self):
        self.run_operation('disable')
        self.enabled=True  # Prior restore took effect but its response was lost.
        self.run_operation('restore')
        self.assertTrue(self.enabled)
        self.assertEqual(self.changes,[False])
        self.assertFalse(self.path.exists())

    def test_restore_other_robot_snapshot_rejected(self):
        self.run_operation('disable')
        with patch.object(dog_audio,'device_id',return_value='different'), self.assertRaises(RuntimeError):
            self.run_operation('restore')
        self.assertEqual(self.changes,[False])


def load_tests(loader, _tests, _pattern):
    suite=unittest.TestSuite()
    suite.addTests(loader.loadTestsFromTestCase(MediaTests))
    suite.addTests(loader.loadTestsFromTestCase(ChatTests))
    suite.addTest(SpeechIntegrationTests('test_speech_uses_existing_receiver_then_dance'))
    return suite


if __name__=='__main__':
    unittest.main()
