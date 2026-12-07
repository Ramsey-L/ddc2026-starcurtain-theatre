"""Device-local ROS bridge helpers. Default: print plan; --execute: contact robot."""
import argparse
import array
import json
import os
from pathlib import Path
import sys
import time
import wave


def check_device():
    import pwd
    if pwd.getpwuid(os.getuid()).pw_name != 'vbot':
        raise RuntimeError('Run in the robot vbot shell')
    for key, value in [('ROS_DOMAIN_ID','178'),('ROS_LOCALHOST_ONLY','1')]:
        if os.environ.get(key) != value:
            raise RuntimeError(f'Load official environment: {key}={value}')
    if not Path('/opt/vita/aorta/edu/edu_session.json5').is_file():
        raise RuntimeError('Official robot environment missing')


def device_id():
    return Path('/etc/machine-id').read_text().strip()


def chat(node, rclpy, mode, snapshot):
    from speech_msgs.srv import SpeechControl
    client = node.create_client(SpeechControl, '/speech_control')
    if not client.wait_for_service(timeout_sec=5):
        raise TimeoutError('speech_control not available')

    def call(kind, enable=False):
        request = SpeechControl.Request()
        request.request_type, request.enable = kind, enable
        future = client.call_async(request)
        rclpy.spin_until_future_complete(node, future, timeout_sec=6)
        if not future.done():
            raise TimeoutError('Speech policy result unknown; query before retry')
        result = future.result()
        if result is None or not result.success:
            raise RuntimeError('Speech policy rejected: ' + str(getattr(result,'message','no result')))
        return result

    current = call(2).chat_function_status
    if mode == 'query':
        print(json.dumps(dict(chat_enabled=current)))
        return
    if mode == 'disable':
        # Save before changing; exclusive creation preserves the original state on reruns.
        with snapshot.open('x', encoding='utf-8') as output:
            json.dump(dict(device_id=device_id(),chat_enabled=current),output)
            output.flush()
            os.fsync(output.fileno())
        target = False
    else:
        saved = json.loads(snapshot.read_text(encoding='utf-8'))
        if saved['device_id'] != device_id() or type(saved['chat_enabled']) is not bool:
            raise RuntimeError('Snapshot identity or state mismatch')
        target = saved['chat_enabled']
        if current == target:
            snapshot.rename(snapshot.with_name(snapshot.name + '.restored-' + str(time.time_ns())))
            print(json.dumps(dict(chat_enabled=current,verified=True,already_restored=True)))
            return
        if current:
            raise RuntimeError('Chat already enabled; inspect current policy before restoring')
    call(4,target)
    actual = call(2).chat_function_status
    if actual != target:
        raise RuntimeError('Speech policy verification failed; keep snapshot for recovery')
    print(json.dumps(dict(chat_enabled=actual,verified=True,snapshot=str(snapshot))))
    if mode == 'restore':
        snapshot.rename(snapshot.with_name(snapshot.name + '.restored-' + str(time.time_ns())))


def pcm(node, rclpy, filename, gain):
    from aorta_msgs.msg import PcmPlayback
    from rclpy.qos import QoSProfile, ReliabilityPolicy, DurabilityPolicy
    qos = QoSProfile(depth=5, reliability=ReliabilityPolicy.RELIABLE,
                     durability=DurabilityPolicy.VOLATILE)
    publisher = node.create_publisher(PcmPlayback,'/audio/play_pcm',qos)
    end = time.monotonic()+5
    while publisher.get_subscription_count() == 0:
        if time.monotonic() > end:
            raise TimeoutError('No PCM subscriber')
        rclpy.spin_once(node,timeout_sec=.1)
    # Exactly one ROS publisher is required by the delivered bridge contract.
    if node.count_publishers('/audio/play_pcm') != 1:
        raise RuntimeError('Coordinate the existing PCM publisher before playback')
    with wave.open(str(filename),'rb') as audio:
        if (audio.getframerate(),audio.getsampwidth(),audio.getnchannels()) != (16000,2,1):
            raise ValueError('Use 16 kHz, 16-bit mono PCM WAV')
        if not 0 < audio.getnframes() <= 16000*600:
            raise ValueError('Audio must be between 0 and 600 seconds')
        start = time.monotonic()
        seq=0
        while rclpy.ok():
            raw = audio.readframes(320)
            if not raw:
                break
            due = start+seq*.020
            delay = due-time.monotonic()
            if delay > 0:
                time.sleep(delay)
            elif delay < -.060:
                raise TimeoutError('PCM pacing slipped >60 ms; playback stopped for review')
            samples = array.array('h',raw)
            if sys.byteorder != 'little':
                samples.byteswap()
            message = PcmPlayback()
            message.frame_sequence=seq
            message.sample_rate=16000
            message.bit_depth=16
            message.num_channels=1
            message.audio_data=[round(v*gain) for v in samples]
            message.num_samples=len(samples)
            publisher.publish(message)
            rclpy.spin_once(node,timeout_sec=0)
            seq+=1
        print(json.dumps(dict(frames_submitted=seq,playback_completion_ack=False)))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation',choices=['chat-query','chat-disable','chat-restore','pcm'])
    parser.add_argument('--execute',action='store_true')
    parser.add_argument('--snapshot',type=Path,default=Path('/userdata/vbot/theatre-chat-state.json'))
    parser.add_argument('--wav',type=Path,default=Path(__file__).parent/'music/theatre_dog_16k.wav')
    parser.add_argument('--gain',type=float,default=.35)
    args=parser.parse_args()
    if not 0 < args.gain <= 1:
        parser.error('gain must be in (0,1]')
    if not args.execute:
        print(json.dumps(dict(execute=False,operation=args.operation,wav=str(args.wav),snapshot=str(args.snapshot))))
        return
    check_device()
    import rclpy
    rclpy.init()
    node=rclpy.create_node('theatre_audio_helper')
    try:
        if args.operation=='pcm':
            pcm(node,rclpy,args.wav,args.gain)
        else:
            chat(node,rclpy,args.operation.removeprefix('chat-'),args.snapshot)
    finally:
        node.destroy_node()
        rclpy.shutdown()


if __name__=='__main__':
    main()
