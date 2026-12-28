"""O5 v5 interaction check. No speech recognition, images or utterances retained."""
import asyncio
from array import array
import base64
import hashlib
from collections import deque
from contextlib import contextmanager
import json
import math
import os
import stat
import sys
import time

POLICY = (
    "像面对面聊天一样，结合用户的话、眼前的画面和前文，听懂他此刻想得到什么。"
    "还在找词、思考或说等一下时就等他讲完。播报中单独的嗯、对、嗯嗯、对对、好的、是的都是附和，"
    "不中断、不回应附和、不重讲，按原节奏讲下去。如果后面还有新要求，要听完整句，以后面的新要求为准。"
    "用户要停就停。插话里的短命令、新请求和问题都优先于之前的任务，不必先说停。"
    "例如讲故事中听到“讲个笑话”，立即放下故事，直接讲笑话，不续讲、不要求重复。"
    "用自然语速和停顿，说清楚句尾。不要把自己的回声当成用户指令。"
)
DIALOGUE_STYLE = (
    "按用户的意图和对话情境决定说多少，优先遵循用户对详略、风格和节奏的要求。"
    "问颜色、要个数字、确认一件事，直接回答就好。轻松闲聊就接住对方的话，给对方说话的空间。"
    "问为什么、希望学会做法或需要比较时，把关键原因、过程和取舍讲明白，必要时举个贴近眼前的例子。"
    "要听故事时就把故事讲出来。没指定题材可以自己选，让人物经历事情、有变化、有结局。"
    "别用梗概或一句开场代替整个故事。没有新要求或只是附和时自然讲下去，句间可以换气，无需等用户说继续。"
    "意思表达完整就收住，不机械追问。听到停下、换题或纠正时，随时让位，优先回应最新意图。"
)
FINISH_CHECK = (
    "【内部完整性检查，不要说出检查】上一句可能在中间断了。仅当你确实没有讲完且用户没有插话时，"
    "从断处自然接续，把用户要听的内容讲完整，不要从头重讲。若意思已完整、用户要停止或等待、提出新问题或"
    "你不确定，请保持安静。不调用工具，不播报旧结果。"
)
QUESTION_CHECK = (
    "【内部提醒，不读出】刚才旧播报已停止。请现在用语音直接回答用户插话里尚未回答的最新问题或请求，"
    "不要等用户重复，不要只说已停止，不要恢复旧讲解或重复执行工具。"
    "若只是要求停止、等待、附和、还在说、听不清或已回答，保持安静。"
)
SWITCH_CHECK = (
    "【内部接力提示，不读出】新要求已经通过刚才的语音给出，当前必须直接用语音回答它，"
    "禁止继续旧话题、复述旧内容或重复旧回答。没听清新要求时就直接向用户确认，"
    "不要继续旧话题。不要调用 take_turn，不要保持安静。"
)
SWITCH_FOLLOWUP = (
    "【内部接力提示 2，不读出】刚才的新要求仍未得到回答。现在必须立刻用语音回答它，"
    "禁止继续旧话题或重复旧回答，也不要保持安静。若没听清新要求，就直接向用户确认。"
)
HANDOFF = (
    "【内部话轮切换，不读出】根据最近的用户语音判断。换题、新请求或纠正时，立即放下旧内容，"
    "听完直接回答新请求，不等用户再问，不回到旧话题。只是附和则从断处继续未讲完的内容。"
    "要求停下、等待、尚未说完或听不清时保持安静。不要重复已答内容或重复调用工具。"
)
INTENT_CHECK = (
    "【内部判断 %d，不读出】立即调用一次 take_turn，turn 必须填 %d。"
    "新要求、问题，或说完停后还提问：action=reply；仅要求停或等：action=stop；"
    "只是附和（嗯、对、好的等）、笑声、环境音、回声或无需动作：action=none，"
    "并按原语速继续原话。只允许 turn 和 action。收到 tool_result 后不要再次调用，"
    "也不要猜下一个编号。"
)
def intent_check(turn):
    return INTENT_CHECK % (turn, turn)
TURN_TOOL = {"type":"function","function":{
    "name":"take_turn", "description":"内部判断要求时必须调用。换题或在停/等待之后又提出问题用 reply；只是要求停止或等待用 stop；附和作用 none。",
    "parameters":{"type":"object","properties":{"turn":{"type":"integer"},
        "action":{"type":"string","enum":["reply","stop","none"]}},
        "required":["turn","action"],"additionalProperties":False}}}
RESUME_CHECK = (
    "【内部提醒，不读出】回听刚才的短声。若是新请求、纠正或问题，现在直接用语音回答，禁止续讲旧话题，"
    "无需再调用 take_turn 或等用户重复。只有明确是附和且原话未讲完时才从断处继续。"
    "要求停止、等待、听不清、噪声或已回答时保持安静。"
)
PROMPT = (
    POLICY +
    "用户说‘检查链路’或‘测一下链路’时必须立刻调用 check_stream 一次。这个工具需要六秒，"
    "在工具运行时继续听，并同步回答他要求你讲的内容。"
    "问结果就给结果，问怎么算就讲清算法和必要的算式。"
    "只在用户明确要求测量时调用工具，一次请求只测一次。普通对话、附和、计算和倾听不重新调用。"
    "收到工具结果后在自然停顿处报告实测音频包数，不编数字。用户若已换题、要求停下或等待，不播报旧结果。"
)
TOOLS = [{"type": "function", "function": {
    "name": "check_stream",
    "description": "用户要求检查链路时调用。异步统计未来六秒的音频包和视频帧，不保存内容。",
    "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False}
}}]


DECISION_WINDOW = 8
SWITCH_OVERLAP_THRESHOLD = 0.25


def _text_letters(text):
    return "".join(ch.lower() for ch in text if ch.isalnum())


def _text_grams(text):
    body = _text_letters(text)
    return {body[i:i+2] for i in range(len(body)-1)}


class PlaybackReference:
    """Short-lived 20 ms energy envelopes, never speech samples or text."""
    def __init__(self):
        self.blocks = deque(maxlen=850)

    def add(self, encoded, rate, start):
        # Downsample only for estimating energy. Original audio is forwarded.
        try:
            samples = array("f")
            samples.frombytes(base64.b64decode(encoded, validate=True))
        except (ValueError, TypeError):
            return
        if sys.byteorder != "little":
            samples.byteswap()
        n = rate // 50
        for i in range(0, len(samples)-n+1, n):
            window = samples[i:i+n:max(1,n//80)]
            power = sum(x*x for x in window)/len(window)
            if math.isfinite(power) and 0 <= power <= 1:
                self.blocks.append((start+i/rate, math.sqrt(power)))

    def matches(self, levels, now, quiet=False):
        # Account for the capture unit, device buffering and playback delay.
        # Reject flat signals and weak coincidences. This affects stop
        # decisions only. The microphone packet is never attenuated.
        ref = [v for ts,v in self.blocks if now-2.6 <= ts <= now+.3]
        if quiet and levels:
            # The mic history may include silence before the first playout.
            # Compare only the active span, retaining the gaps between words.
            indices = [i for i,x in enumerate(levels) if x >= QUIET_MIN]
            if indices and indices[-1]-indices[0] >= 17:
                levels = list(levels)[indices[0]:indices[-1]+1]
        n = len(levels)
        if n < 18 or len(ref) < min(38,n) or (not quiet and max(levels) < .006):
            return False
        avg = sum(levels)/n
        x = [v-avg for v in levels]
        energy = sum(v*v for v in x)
        if energy < (1e-7 if quiet else 1e-5):
            return False
        ref = [0.]*12 + ref + [0.]*12
        for i in range(len(ref)-n+1):
            y = ref[i:i+n]
            mean = sum(y)/n
            var = sum((v-mean)**2 for v in y)
            if var < (1e-7 if quiet else 1e-5):
                continue
            cross = sum(a*b for a,b in zip(x,y))
            if cross > .76*math.sqrt(energy*var):
                return True
        return False


class LiveMic:
    """Read the native post-AEC PCM16 stream before its one-second packetizer."""
    def __init__(self):
        self.receiver = None

    @contextmanager
    def attach(self, config):
        # File::create on this procfd can only reopen the anonymous pipe.
        # No regular file fallback, no second microphone or persistent PCM.
        if config is None or not sys.platform.startswith("linux"):
            yield
            return
        loop = asyncio.get_running_loop()
        reader = writer = None
        try:
            reader, writer = os.pipe()
            os.set_blocking(reader, False)
            path = f"/proc/{os.getpid()}/fd/{writer}"
            if not stat.S_ISFIFO(os.stat(path).st_mode):
                raise OSError("no pipe")
            loop.add_reader(reader, self.drain, reader)
        except (OSError, NotImplementedError):
            for fd in (reader, writer):
                if fd is not None:
                    os.close(fd)
            yield
            return
        previous = config.get("micDumpPath", "")
        config.update(micDebugDump=True, micDumpPath=path)
        try:
            yield
        finally:
            config.update(micDebugDump=False, micDumpPath=previous)
            loop.remove_reader(reader)
            os.close(writer)
            os.close(reader)

    def drain(self, reader):
        # Drain even when the WebSocket is disconnected or playback is idle.
        try:
            chunk = os.read(reader, 65536)
        except BlockingIOError:
            return
        if chunk and self.receiver:
            self.receiver(chunk)


def voice_period(block, minimum=.72):
    """Estimate a voiced period in 4 kHz samples. Keep no waveform history."""
    x = [sum(block[i:i+4]) for i in range(0,320,4)]
    mean = sum(x)/len(x)
    x = [v-mean for v in x]
    energy = sum(v*v for v in x)
    if not energy:
        return 0
    # First positive autocorrelation peak in the 83-364 Hz band.
    # Normalize both halves, so louder noise alone cannot pass.
    left = right = energy
    best, period = minimum, 0
    for lag in range(1,49):
        left -= x[-lag]**2
        right -= x[lag-1]**2
        if lag < 11 or min(left,right) < .12*energy:
            continue
        score = sum(a*b for a,b in zip(x,x[lag:]))/math.sqrt(left*right)
        if score > best:
            best, period = score, lag
        elif period and score < best-.04:
            break
    return period


QUIET_MIN = .0011


def brief_voice(levels, periods):
    """Protect one or two compact voiced bursts until O5 interprets them.

    Count valleys in energy, not pitch-tracker dropouts inside one vowel.
    A loud acknowledgement needs the same protection as a soft one.
    """
    voiced = [i for i,p in enumerate(periods) if p and levels[i] >= QUIET_MIN]
    if len(voiced) < 3:
        return False
    floor = max(QUIET_MIN, .35*sorted(levels[i] for i in voiced)[len(voiced)//2])
    groups = []
    for i in voiced:
        if levels[i] < floor:
            continue
        if (not groups or any(levels[k] < floor and levels[k+1] < floor
                              for k in range(groups[-1][-1]+1,i-1))):
            groups.append([])
        groups[-1].append(i)
    spans = [g[-1]-g[0]+1 for g in groups if len(g) >= 2]
    return 0 < len(spans) <= 2 and sum(spans) <= 31


def connected_phrase(levels, periods):
    """Find distinct voiced sections even when consonants never fall silent."""
    if len(levels) < 20 or not periods[-1] or not periods[-2]:
        return False
    # Track adjacent, coherent frames. A solitary pitch estimate (or dropout)
    # must not by itself be counted as a new syllable.
    pairs = [i for i in range(1,len(periods))
             if periods[i] and periods[i-1] and abs(periods[i]-periods[i-1]) <= 3]
    if not pairs or pairs[-1] != len(periods)-1:
        return False
    for k in range(len(pairs)-1,0,-1):
        if pairs[k]-pairs[k-1] > 17:  # unrelated utterances over 300 ms apart
            pairs = pairs[k:]
            break
    if len(pairs) < 5 or pairs[-1]-pairs[0] < 18:
        return False
    if len(pairs)+1+sum(b-a > 1 for a,b in zip(pairs,pairs[1:])) < 8:
        return False
    span = list(levels)[pairs[0]-1:]
    if max(span) < max(1.8*QUIET_MIN, 1.5*sorted(span)[len(span)//5]):
        return False
    # A repeated pitch shift within a burst can separate connected vowels.
    # Measure over pairs, not raw maxima, to reject pitch-tracker outliers.
    centers = [(periods[i-1]+periods[i])/2 for i in pairs]
    if max(centers)-min(centers) < 2:
        return False
    sections = 1
    start, anchor = pairs[0], centers[0]
    for k in range(1,len(pairs)):
        i = pairs[k]
        gap = i-pairs[k-1]
        if gap >= 4:
            sections += 1
        # A gradual pitch glide in a single "嗯" or "对" is still one vowel.
        elif (i-start >= 4 and k+1 < len(pairs) and pairs[k+1] == i+1
              and (gap > 1 or (k >= 2 and abs(centers[k]-centers[k-2]) >= 2.5))
              and abs(centers[k]-anchor) >= 3 and abs(centers[k+1]-anchor) >= 3
              and abs(centers[k+1]-centers[k]) <= 2):
            sections += 1
        else:
            continue
        if sections >= 3:
            return True
        start, anchor = i, centers[k]
    return False


def quiet_phrase(levels, periods):
    """Look for two distinct groups of voiced frames above the local floor."""
    if len(levels) < 20 or not periods[-1]:
        return False
    # Estimate background from the quieter fifth of the same 1.2 s.
    # A moment of silence alone should not promote a steady background.
    floor = max(QUIET_MIN, 2.1*sorted(levels)[len(levels)//5])
    voiced = [i for i,p in enumerate(periods) if p and levels[i] >= floor]
    if len(voiced) < 8 or voiced[-1] != len(levels)-1:
        return False
    # Do not join unrelated sounds across half a second of silence.
    for k in range(len(voiced)-1,0,-1):
        if voiced[k]-voiced[k-1] > 25:
            voiced = voiced[k:]
            break
    if len(voiced) < 8 or voiced[-1]-voiced[0] < 19:
        return False
    pitch = sorted(periods[i] for i in voiced)
    if pitch[-2]-pitch[1] < 3 or max(levels[i] for i in voiced) < 1.8*floor:
        return False
    # A coherent pair on both sides of a pause helps reject random peaks.
    pairs = [a for a,b in zip(voiced,voiced[1:])
             if b == a+1 and abs(periods[a]-periods[b]) <= 3]
    if len(pairs) < 2:
        return False
    begin = max(pairs[0]+2, voiced[2]+1)
    end = min(pairs[-1], voiced[-3])
    # A soft consonant between vowels need not fall all the way to silence.
    dip = max(floor,.45*sorted(levels[i] for i in voiced)[len(voiced)//2])
    dips = sum(1 for i in range(begin,end-1)
               if levels[i] < dip and levels[i+1] < dip)
    # A long near-silent gap after a short interjection ("嗯，对") is not a
    # new request. Keep the 240 ms inserted pause of a real request.
    return 0 < dips <= 18


def block_period(block, level):
    # Relax periodicity only below the standard voiced path's absolute floor.
    if level < QUIET_MIN:
        return 0
    return voice_period(block, .63 if level < .0045 else .72)


class LiveGate:
    """Keep the strong path and require voiced variation for softer speech."""
    def __init__(self):
        self.levels = deque(maxlen=60)
        self.periods = deque(maxlen=60)
        self.voiced = self.quiet = self.connected = False
        self.partial = b""
        self.last = None

    def reset(self):
        self.levels.clear()
        self.periods.clear()
        self.partial = b""
        self.last = None

    def feed(self, chunk, gate, now):
        self.voiced = self.quiet = self.connected = False
        if self.last is not None and now - self.last > .3:
            self.reset()
        self.last = now
        data = self.partial + chunk
        end = len(data) // 640 * 640
        self.partial = data[end:]
        for start in range(0, end, 640):
            block = array("h", data[start:start+640])
            if sys.byteorder != "little":
                block.byteswap()
            power = sum(x*x for x in block)/320 - (sum(block)/320)**2
            level = math.sqrt(max(0, power))/32768
            self.levels.append(level)
            floor = max(.0045, 1.8*gate.noise)
            self.periods.append(block_period(block,level))
            if connected_phrase(self.levels,self.periods):
                if gate.reference.matches(self.levels,now-(end-start-640)/32000,quiet=True):
                    continue
                self.connected = self.voiced = True
                self.quiet = max(self.levels) < .006
                self.reset()
                return True
            recent = list(self.levels)[-25:]
            quiet = False
            active = [x for x in recent if x >= max(.009, 3*gate.noise)]
            strong = (len(active) >= 18 and max(active) >= min(active)*1.35
                      and sum(x >= max(.024, 4*gate.noise) for x in active) >= 12)
            if not strong:
                periods = sorted(p for p,x in zip(list(self.periods)[-25:],recent) if p and x >= floor)
                audible = [x for x in recent if x >= max(.006, 2.5*gate.noise)]
                sustained = (len(audible) >= 18 and len(periods) >= 14
                             and periods[-3]-periods[2] >= 2 and max(audible) >= 1.7*min(audible))
                if not sustained:
                    if self.syllables(floor):
                        recent = list(self.levels)[-40:]
                    elif quiet_phrase(self.levels,self.periods):
                        recent = list(self.levels)
                        quiet = True
                    else:
                        continue
            if brief_voice(self.levels,self.periods):
                continue
            if gate.reference.matches(recent, now-(end-start-640)/32000,quiet=quiet):
                continue
            self.voiced = not strong
            self.quiet = quiet
            self.reset()
            return True
        return False

    def syllables(self, floor):
        levels = list(self.levels)[-40:]
        tones = list(self.periods)[-40:]
        voiced = [i for i,p in enumerate(tones) if p and levels[i] >= floor]
        if len(voiced) < 8 or voiced[-1]-voiced[0] < 20 or voiced[-1] != len(levels)-1:
            return False
        periods = sorted(tones[i] for i in voiced)
        if periods[-2]-periods[1] < 3:
            return False
        if sum(x >= floor for x in levels) < 12 or max(levels) < 2.5*floor:
            return False
        if not any(levels[i] < floor and levels[i+1] < floor
                   for i in range(voiced[2]+1, voiced[-3]-1)):
            return False
        return True


class SpeechGate:
    """Conservative, post-AEC energy gate on Harness's one-second float32 units."""
    def __init__(self):
        self.recent = deque(maxlen=25)
        self.levels = deque(maxlen=60)
        self.periods = deque(maxlen=60)
        self.protected = set()
        self.connected = False
        self.brief = False
        self.quiet = False
        self.noise = .003
        self.last = None
        self.activity = None
        self.reference = PlaybackReference()
        self.echo = self.candidate = False
        self.strong = 0

    def reset(self):
        self.recent.clear()
        self.levels.clear()
        self.periods.clear()
        self.last = None

    def detect(self, packet, speaking, now):
        self.protected.clear()
        self.connected = False
        self.brief = False
        self.quiet = False
        self.activity = None
        self.echo = self.candidate = False
        self.strong = 0
        encoded = packet.get("audio_base64")
        if (not isinstance(encoded, str) or len(encoded) != 85336
                or packet.get("sample_rate", 16000) != 16000):
            self.reset()
            return False
        try:
            values = array("f")
            values.frombytes(base64.b64decode(encoded, validate=True))
        except ValueError:
            self.reset()
            return False
        if sys.byteorder != "little":
            values.byteswap()
        if len(values) != 16000:
            self.reset()
            return False
        levels = []
        for start in range(0, len(values), 320):
            block = values[start:start+320]
            mean = sum(block) / 320
            power = sum(x*x for x in block) / 320 - mean*mean
            if not math.isfinite(power) or power > 1:
                self.reset()
                return False
            levels.append(math.sqrt(max(0, power)))
        self.activity = sum(v >= max(.006, 3*self.noise) for v in levels)
        self.strong = sum(v >= max(.024, 4*self.noise) for v in levels)
        if not speaking:
            self.reset()
            self.noise = .8 * self.noise + .2 * min(.012, sorted(levels)[9])
            return False
        if ((self.activity >= 3 and self.reference.matches(levels,now))
                or (self.activity < 3 and max(levels) >= QUIET_MIN
                    and self.reference.matches(levels,now,quiet=True))):
            self.echo = True
            self.reset()
            return False
        if self.last is None or now - self.last > 1.6:
            self.reset()
        self.last = now
        threshold = max(.009, self.noise * 3)
        strong = False
        for level in levels:
            self.recent.append(level)
            # Low-level sustained sound is a candidate, not a command.
            # Wait for a server yield unless near speech is also strong.
            if sum(x >= threshold for x in self.recent) >= 18:
                self.candidate = True
            if self.candidate and sum(x >= max(.024,4*self.noise) for x in self.recent) >= 12:
                strong = True
        # A word can start at the end of one packet and finish in the next.
        # Preserve its voiced onset even before there is enough evidence to cut.
        previous = 0
        voiced = 0
        phrase = False
        floor = max(QUIET_MIN, 2.1*sorted(levels)[10])
        for i,level in enumerate(levels):
            period = block_period(values[i*320:i*320+320],level)
            voiced += int(bool(period))
            if (period and previous and abs(period-previous) <= 3
                    and min(level,levels[i-1]) >= floor):
                self.protected.update(range(max(0,i-2),min(50,i+2)))
            previous = period
            self.levels.append(level)
            self.periods.append(period)
            connected = period and not self.connected and connected_phrase(self.levels,self.periods)
            if connected or (not phrase and period and quiet_phrase(self.levels,self.periods)):
                if self.reference.matches(self.levels,now-(49-i)/50,quiet=True):
                    self.echo = True
                    self.protected.clear()
                    self.reset()
                    return False
                phrase = True
                if connected:
                    self.connected = True
        self.brief = not self.connected and voiced >= 3 and brief_voice(self.levels,self.periods)
        if self.brief:
            return False
        if strong or phrase:
            self.quiet = phrase and not strong
            self.reset()
            return True
        return False


class Duplex:
    def __init__(self, clock=time.monotonic, seconds=6):
        self.clock, self.seconds = clock, seconds
        self.speaking = self.thinking = False
        self.pending = None
        self.task = None
        self.startup = None
        self.history = set()
        self.aborted = set()
        self.closed = False
        self.idle = 0
        self.gate = SpeechGate()
        self.live = LiveGate()
        self.wait_for_input = False
        self.handoff_next = False
        self.decision = None
        self.decisions = {}
        self.generation = 0
        self.recent_ids = deque(maxlen=32)
        self.old_ids = deque(maxlen=64)
        self.unit_inputs = {}
        self.old_units = set()
        self.recent_audio = deque(maxlen=8)
        self.retired_audio = deque(maxlen=16)
        self.last_retire = -100
        self.active_since = 0
        self.play_until = 0
        self.unit = None
        self.last_input = self.stop_at = None
        self.quiet_units = 0
        self.finish_at = None
        self.last_finish = -100
        self.awaiting_finish = False
        self.sentence_end = None
        self.reply_checked = False
        self.post_switch_at = None
        self.post_switch_serial = 0
        self.recent_text = deque(maxlen=160)
        self.switch_before_grams = None
        self.switch_text_after = []
        self.result_waiting = False
        self.short_at = self.review_at = None
        self.last_review = -100
        self.stats = dict(auto_done=0, auto_in=0, auto_out=0, auto_video=0, auto_overlap=0,
                          forced_listens=0,
                          live_bytes=0, live_stop=0, voiced_stop=0, quiet_stop=0, local_stop=0,
                          brief_held=0, connected_stop=0, intent_checks=0, semantic_switch=0,
                          semantic_stop=0, semantic_none=0, semantic_accept_playing=0, semantic_accept_idle=0,
                          decision_ms=[], check_to_cut_ms=[], fast_cut=0, fast_lead_ms=[], fast_cancelled=0,
                          stale_by_unit=0, stale_by_id=0, stale_replay=0, unknown_first=0,
                          take_turn_results_sent=0, post_switch_prompts=0,
                          post_switch_audio=0, post_switch_audio_ms=0, post_switch_audio_ms_list=[],
                          post_switch_audio_within_3s=0, post_switch_no_audio_3s=0,
                          post_switch_followups=0,
                          post_switch_overlap_list=[], post_switch_old_answer=0,
                          post_switch_new_answer=0, post_switch_unclassified=0,
                          last_reject_turn=0, last_reject_turn_delta=0,
                          reject_turn_deltas=[],
                          stop_playback_calls=0, local_listen_sent=0,
                          semantic_calls=0, semantic_rejected=0, probe_intents=0,
                          semantic_reject_args=0, semantic_reject_turn=0,
                          semantic_reject_expired=0, semantic_reject_cancelled=0,
                          semantic_reject_closed=0, decision_timeout=0,
                          decision_cleared_speech=0,
                          handoff_checks=0, handoff_yields=0, late_deltas=0,
                          dropped_audio=0, short_yields=0, resume_checks=0,
                          audio_in=0, video_in=0, audio_out=0, listen=0, listen_run=0,
                          yield_events=0, think_events=0, input_during_speech=0,
                          input_during_think=0, speech_during_think=0, tool_started=0,
                          tool_done=0, tool_cancelled=0, tool_rejected=0, tool_send_errors=0,
                          cancel_server=0, cancel_local=0, cancel_close=0, tool_yields=0,
                          tail_listens=0, tail_protected=0,
                          gate_invalid=0, gate_quiet=0, gate_below_trigger=0, gate_tail=0,
                          tail_stop=0, tail_held=0, quiet_drain=0, brief_drain=0,
                          question_checks=0, audio_after_stop=0, after_check_audio=0,
                          short_followups=0, silent_after_check=0,
                          unit_starts=0, peak_queue_ms=0, tail_released=0,
                          tool_result_audio=0, long_drain=0, listen_mid=0, eos_mid=0,
                          finish_checks=0, finish_audio=0, clear_queue_ms=0,
                          echo_matches=0, soft_candidates=0, guarded_yields=0,
                          input_during_tool=0, output_during_tool=0, think_during_tool=0,
                          input_speech_tool=0, input_speech_think_tool=0, elapsed_ms=0)

    def start_window(self):
        if self.startup is None and not self.closed:
            self.startup = asyncio.create_task(self.window(self.stats.copy()))

    async def window(self, baseline):
        await asyncio.sleep(self.seconds)
        if self.closed:
            return
        for key, source in (("auto_in", "audio_in"), ("auto_out", "audio_out"),
                            ("auto_video", "video_in"), ("auto_overlap", "input_during_speech")):
            self.stats[key] = self.stats[source] - baseline[source]
        self.stats["auto_done"] = 1

    def input(self, packet):
        s = self.stats
        if packet.get("video_frames"):
            s["video_in"] += 1
        if not packet.get("audio_base64"):
            return
        s["audio_in"] += 1
        self.wait_for_input = False
        s["input_during_speech"] += int(self.speaking)
        s["input_during_think"] += int(self.thinking)
        if self.pending:
            s["input_during_tool"] += 1
            s["input_speech_tool"] += int(self.speaking)
            s["input_speech_think_tool"] += int(self.speaking and self.thinking)

    def interrupt(self, packet, tail=False):
        now = self.clock()
        active = self.speaking or tail
        if active and tail:
            self.stats["gate_tail"] += 1
        detected = self.gate.detect(packet, active, now)
        self.stats["echo_matches"] += int(self.gate.echo)
        self.stats["soft_candidates"] += int(self.gate.candidate and not detected)
        self.last_input = now
        if self.gate.brief:
            self.stats["brief_held"] += 1
        if self.gate.activity is None or self.gate.activity > 14:
            self.finish_at = None
        if not detected:
            if active:
                label = ("gate_invalid" if self.gate.activity is None else
                         "gate_quiet" if not self.gate.activity else "gate_below_trigger")
                self.stats[label] += 1
            if self.speaking:
                activity = self.gate.activity
                if self.gate.brief:
                    self.short_at = now
                elif activity is None or activity > 14:
                    self.short_at = None
                elif activity >= 3:
                    self.short_at = now
            return False
        self.stats["quiet_stop"] += int(self.gate.quiet)
        self.stats["connected_stop"] += int(self.gate.connected)
        # A local cut can arrive while the model is still answering the
        # short-sound check for the same user request. Keep those decisions
        # so its take_turn can still trigger the switch prompt.
        self.cut(now, tail, keep_decisions=True)
        return True

    def live_interrupt(self, chunk, tail):
        self.stats["live_bytes"] += len(chunk)
        if self.closed or not (self.speaking or tail):
            self.live.reset()
            return False
        now = self.clock()
        if not self.live.feed(chunk, self.gate, now):
            return False
        self.cut(now, tail, keep_decisions=True)
        self.stats["voiced_stop"] += int(self.live.voiced)
        self.stats["connected_stop"] += int(self.live.connected)
        self.stats["quiet_stop"] += int(self.live.quiet)
        self.wait_for_input = True
        self.stats["live_stop"] += 1
        return True

    def await_reply(self, now):
        # Sending HANDOFF is not evidence that the model has answered.
        self.stop_at = now
        self.quiet_units = 0
        self.reply_checked = False
        self.finish_at = self.review_at = None

    def sources(self, before_request=False, request_id=...):
        """Snapshot input and unit ownership before a possibly slow decision."""
        ids = list(self.recent_ids)
        request = None
        if before_request:
            if request_id is ...:
                # Legacy callers without a packet id: the newest id was added
                # by this request, as in v1.2.25's original snapshot.
                request = ids.pop() if ids else None
            elif request_id:
                # Exclude only the id that really belongs to this request. A
                # request without an id must not pop an older input's id.
                request = request_id
                for i in range(len(ids)-1,-1,-1):
                    if ids[i] == request_id:
                        del ids[i]
                        break
        units = {k:v for k,v in self.unit_inputs.items() if not request or v != request}
        known = [v for v in units.values() if v]
        if isinstance(self.unit,str) and self.unit != request:
            known.append(self.unit)
        return known+ids, units

    def retire(self, sources, keep_decisions=False):
        ids, units = sources
        self.last_retire = self.clock()
        for ident in ids:
            if ident not in self.old_ids:
                self.old_ids.append(ident)
        for u,ident in self.unit_inputs.items():
            if ident in self.old_ids or (u in units and units[u]==ident):
                self.old_units.add(u)
        self.retired_audio.extend(self.recent_audio)
        self.recent_audio.clear()
        if not keep_decisions:
            self.decisions.clear()
        self.decision = None
        self.post_switch_at = None
        self.post_switch_serial += 1

    def cut(self, now, tail, old=None, keep_decisions=False):
        self.handoff_next = True
        self.retire(self.sources() if old is None else old, keep_decisions=keep_decisions)
        self.live.reset()
        self.gate.reset()
        self.short_at = self.sentence_end = None
        self.stats["tail_stop"] += int(tail)
        self.record_clear()
        self.play_until = 0
        self.await_reply(now)
        self.speaking = False
        self.stats["local_stop"] += 1
        self.stats["tool_yields"] += int(bool(self.pending))

    def route_input(self, packet):
        """Associate the interruption with the original audio, including during a tail."""
        if not packet.get("audio_base64"):
            return False
        ident = packet.get("input_id")
        now = self.clock()
        handoff = (self.handoff_next and self.stop_at is not None and now-self.stop_at < 1.2
                 and bool(ident) and isinstance(ident,str) and self.gate.activity is not None)
        self.handoff_next = False
        if isinstance(ident,str) and ident:
            self.recent_ids.append(ident)
        return handoff

    def request_intent(self, request_id=...):
        self.generation += 1
        self.quiet_units = 0
        self.finish_at = self.review_at = None
        now = self.clock()
        old = self.sources(before_request=True, request_id=request_id)
        self.decision = (self.generation, now, old)
        self.decisions[self.generation] = (now, old)
        # Keep a short history: another brief sound may overwrite the current
        # decision before the model's tool call for the earlier one arrives.
        for turn in list(self.decisions):
            if now - self.decisions[turn][0] > DECISION_WINDOW:
                del self.decisions[turn]
        self.stats["intent_checks"] += 1
        return intent_check(self.generation)

    def note_cut_latency(self, started, now):
        series = self.stats["check_to_cut_ms"]
        series.append(round((now-started)*1000))
        del series[:-24]

    def resolve_intent(self, args, tail, preview=None):
        """Accept one timely model decision for a recent short utterance."""
        s = self.stats
        if self.closed:
            s["semantic_reject_closed"] += 1
            return None
        if (not isinstance(args, dict) or set(args) != {"turn","action"}
                or type(args["turn"]) is not int):
            s["semantic_reject_args"] += 1
            return None
        if args["action"] not in ("reply","stop","none"):
            s["semantic_reject_args"] += 1
            return None
        turn = args["turn"]
        rec = preview if preview is not None else self.decisions.get(turn)
        if rec is None:
            if self.decision is not None and self.decision[0] != turn:
                s["semantic_reject_turn"] += 1
                s["last_reject_turn"] = turn
                s["last_reject_turn_delta"] = self.generation - turn
                s["reject_turn_deltas"].append(self.generation - turn)
                if len(s["reject_turn_deltas"]) > 20:
                    del s["reject_turn_deltas"][:-20]
            else:
                s["semantic_reject_cancelled"] += 1
            return None
        now = self.clock()
        started, old = rec
        # stream_turn() already checked DECISION_WINDOW when it cleared
        # playback from the complete streamed args. A delayed done still
        # confirms that same decision; only cancel/conflict invalidates it.
        if preview is None and now-started > DECISION_WINDOW:
            s["semantic_reject_expired"] += 1
            return None
        s["decision_ms"].append(round((now-started)*1000))
        del s["decision_ms"][:-24]
        self.decisions.pop(turn, None)
        if self.decision is not None and self.decision[0] == turn:
            self.decision = None
        if args["action"] == "none":
            s["semantic_none"] += 1
            return "none"
        if args["action"] == "reply":
            self.switch_before_grams = _text_grams("".join(self.recent_text)) or None
            self.switch_text_after = []
        playing = self.speaking or tail
        if playing or preview is not None:
            s["semantic_accept_playing"] += 1
        else:
            s["semantic_accept_idle"] += 1
        if playing:
            self.note_cut_latency(started,now)
            self.cut(now,tail,old)
        elif preview is None:
            self.retire(old)
        self.handoff_next = False
        self.short_at = None
        self.await_reply(now if args["action"]=="reply" else None)
        s["semantic_switch" if args["action"]=="reply" else "semantic_stop"] += 1
        return args["action"]

    def record_clear(self):
        self.gate.reference.blocks.clear()
        self.stats["clear_queue_ms"] += max(0,round(1000*(self.play_until-self.clock())))

    def low_activity(self):
        return (self.last_input is not None and self.clock()-self.last_input <= 1.4
                and self.gate.activity is not None and (self.gate.activity <= 14 or self.gate.echo))

    def natural_end(self):
        """An active tail stays interruptible regardless of its length."""
        now = self.clock()
        left = self.play_until - now
        if not self.speaking or self.gate.activity is None or self.last_input is None or now-self.last_input > 1.4:
            return False
        # No sustained local signal and no convincing near voice. A server
        # listen in this case is not sufficient evidence to destroy PCM.
        if not self.gate.brief and not self.low_activity() and (self.gate.candidate or self.gate.strong >= 8):
            return False
        if left <= .05 and not self.gate.echo:
            return False
        self.stats["guarded_yields"] += int(self.gate.echo or self.gate.activity > 14)
        self.stats["quiet_drain" if self.gate.activity <= 2 else "brief_drain"] += 1
        self.stats["long_drain"] += int(left > 1)
        return True

    def observe_sentence(self, msg):
        # Keep only a punctuation flag, never a transcript. Inspect the
        # actual cloud boundary before the native marker can be rewritten.
        kind = msg.get("type")
        if kind == "response.spoken.delta":
            self.finish_at = None
            steps = msg.get("steps")
            parts = (steps if isinstance(steps,list) else [msg])
            for step in parts:
                if not isinstance(step,dict) or step.get("kind","text") != "text":
                    continue
                text = step.get("text")
                if isinstance(text,str):
                    body = text.rstrip().rstrip('”’」』】）"').rstrip()
                    if body:
                        self.sentence_end = body[-1] in "。？！.!?…"
                    self.recent_text.extend(text)
                    if self.switch_before_grams is not None:
                        self.switch_text_after.append(text)
            if self.switch_before_grams is not None and self.switch_text_after:
                after_letters = _text_letters("".join(self.switch_text_after))
                if len(after_letters) >= 8:
                    after = {after_letters[i:i+2] for i in range(len(after_letters)-1)}
                    union = self.switch_before_grams | after
                    overlap = len(self.switch_before_grams & after) / len(union) if union else 0.0
                    s = self.stats
                    s["post_switch_overlap_list"].append(round(overlap, 3))
                    if overlap >= SWITCH_OVERLAP_THRESHOLD:
                        s["post_switch_old_answer"] += 1
                    else:
                        s["post_switch_new_answer"] += 1
                    self.switch_before_grams = None
                    self.switch_text_after = []
        elif kind in ("response.think.begin","response.think.delta",
                      "response.tool_call.begin","response.tool_call.done"):
            self.finish_at = self.sentence_end = None
        elif kind == "response.spoken.end" and msg.get("reason") in ("listen","turn_eos"):
            if self.speaking:
                now = self.clock()
                if self.sentence_end is False:
                    self.stats["listen_mid" if msg["reason"]=="listen" else "eos_mid"] += 1
                if (self.sentence_end is False
                        and self.low_activity() and not self.thinking and not self.pending
                        and now-self.last_finish > 12):
                    self.finish_at = max(now,self.play_until)
            self.sentence_end = None

    def finish_needed(self):
        if self.finish_at is None:
            return False
        if self.decision is not None:
            return False
        age = self.clock()-self.finish_at
        if (self.closed or self.pending or self.thinking or self.speaking
                or age > 3 or self.stop_at is not None or not self.low_activity()):
            self.finish_at = None
            return False
        if age < .9 or self.gate.activity > 2:
            return False
        self.finish_at = self.review_at = None
        self.last_finish = self.clock()
        self.awaiting_finish = True
        self.stats["finish_checks"] += 1
        return True

    def reply_check(self):
        """One follow-up after silence, even if a short turn yielded without a tool."""
        if self.closed:
            return
        now = self.clock()
        short = self.stop_at is None
        if short:
            if self.decision is None:
                return
            started = self.decision[1]
            if now-started > DECISION_WINDOW:
                self.stats["decision_timeout"] += 1
                self.decision = None
                return
        else:
            started = self.stop_at
            if now-started > 10:
                self.stats["silent_after_check"] += int(self.reply_checked)
                self.stop_at = None
                return
            if self.reply_checked:
                return
        if self.gate.activity is None or self.gate.activity > 2:
            self.quiet_units = 0
            return
        self.quiet_units += 1
        if (self.quiet_units < 2 or now-started < 1.8 or self.thinking
                or self.pending or self.speaking or self.play_until > now):
            return
        self.decision = self.finish_at = self.review_at = None
        if short:
            self.stats["short_followups"] += 1
            return RESUME_CHECK
        self.reply_checked = True
        self.stats["question_checks"] += 1
        return QUESTION_CHECK

    def review_needed(self):
        # Never infer meaning from energy or suppress the actual stop. Ask O5
        # once only if an entire subsequent input unit has stayed quiet.
        if self.review_at is None or self.finish_at is not None:
            return False
        if self.decision is not None or self.stop_at is not None:
            return False
        now = self.clock()
        age = now - self.review_at
        if (self.closed or self.pending or self.thinking or self.speaking or
                self.gate.activity is None or self.gate.activity > 1 or age > 2.8):
            self.review_at = None
            return False
        if age < .85:
            return False
        self.review_at = None
        if now - self.last_review < 8:
            return False
        self.last_review = now
        self.stats["resume_checks"] += 1
        return True

    @staticmethod
    def fingerprint(audio):
        # Exact retransmissions only. Ignore short headers, padding and silence.
        if isinstance(audio,str) and len(audio) >= 4096 and len(set(audio[::31])) > 12:
            return hashlib.sha256(audio.encode("utf8")).digest()[:16]
        return None

    def stale(self, msg):
        kind = msg.get("type")
        ident = msg.get("input_id")
        if not isinstance(ident,str) or not ident:
            ident = None
        index = msg.get("unit_index")
        if type(index) is not int:
            index = None
        tag = index if index is not None else ident
        now = self.clock()
        if kind in ("response.unit.started","response.unit.committed"):
            started = kind == "response.unit.started"
            if index is not None:
                # Keep ownership across committed ACKs, including index 0.
                if started or index not in self.unit_inputs or self.unit_inputs[index] is None:
                    if index not in self.unit_inputs and len(self.unit_inputs)>=64:
                        oldest = next(iter(self.unit_inputs))
                        self.old_units.discard(oldest)
                        del self.unit_inputs[oldest]
                    if ident or index not in self.unit_inputs:
                        self.unit_inputs[index] = ident
                    if self.unit_inputs[index] in self.old_ids:
                        self.old_units.add(index)
                    elif ident:
                        self.old_units.discard(index)
            if started:
                self.stats["unit_starts"] += 1
                self.unit, self.active_since = tag, now
            elif tag is None or tag == self.unit:
                self.unit = None
            return False
        if kind not in ("response.spoken.delta","response.spoken.end"):
            return False
        delta = kind == "response.spoken.delta"
        if delta and self.wait_for_input and self.stop_at is not None and now-self.stop_at < 1.2:
            self.stats["dropped_audio"] += int(bool(msg.get("audio")))
            return True

        # Fresh explicit IDs take priority over inferred ownership. Never
        # attribute untagged packets to the last committed unit.
        reason = None
        if ident is not None:
            if ident in self.old_ids:
                reason = "stale_by_id"
        elif index is not None:
            if index in self.old_units:
                reason = "stale_by_unit"
        elif self.unit is not None and now-self.active_since < 1:
            if self.unit in self.old_units or self.unit in self.old_ids:
                reason = "stale_by_unit"
        signature = self.fingerprint(msg.get("audio")) if delta and not reason else None
        if (signature and tag is None and self.unit is None and now-self.last_retire < 8
                and signature in self.retired_audio):
            reason = "stale_replay"
        if reason:
            self.stats[reason] += 1
            if delta:
                self.stats["late_deltas"] += 1
                self.stats["dropped_audio"] += int(bool(msg.get("audio")))
            elif tag is None or tag == self.unit:
                # slot_eos may precede more chunks from the same old unit.
                if msg.get("reason")!="slot_eos" or self.unit_inputs.get(self.unit) not in self.old_ids:
                    self.unit = None
            return True

        if not delta:
            if msg.get("reason")=="listen" and self.stop_at is not None:
                self.stats["handoff_yields"] += 1
            if msg.get("reason") in ("listen","turn_eos","slot_eos"):
                self.unit = None
            return False
        if tag is not None and tag != self.unit:
            self.unit = None
        if self.stop_at is not None and tag is None and self.unit is None and msg.get("audio"):
            self.stats["unknown_first"] += 1
        if signature:
            self.recent_audio.append(signature)
        return False

    def output(self, msg):
        kind = msg.get("type")
        s = self.stats
        if kind in ("response.spoken.delta", "response.tool_call.begin",
                    "response.tool_call.done", "response.think.begin", "response.think.delta"):
            self.review_at = None
        if kind == "response.think.begin" or kind == "response.think.delta":
            if not self.thinking:
                s["think_events"] += 1
                s["think_during_tool"] += int(bool(self.pending))
            self.thinking = True
        elif kind in ("response.think.end", "response.non_spoken.end"):
            self.thinking = False
        elif kind == "response.spoken.delta" and msg.get("audio"):
            if self.post_switch_at is not None:
                self.stats["post_switch_audio"] += 1
                elapsed = round((self.clock()-self.post_switch_at)*1000)
                self.stats["post_switch_audio_ms"] = elapsed
                self.stats["post_switch_audio_ms_list"].append(elapsed)
                if len(self.stats["post_switch_audio_ms_list"]) > 20:
                    del self.stats["post_switch_audio_ms_list"][:-20]
                self.stats["post_switch_audio_within_3s"] += int(elapsed <= 3000)
                self.post_switch_at = None
            # Protect a new answer only after an actual stop or switch
            # prompt. A natural turn boundary alone must not discard a late
            # reply that can still stop the following speech.
            if not self.speaking and self.stop_at is not None:
                if self.decision is not None:
                    s["decision_cleared_speech"] += 1
                self.decision = None
                self.decisions.clear()
            if not self.speaking and self.play_until <= self.clock():
                self.live.reset()
            if self.awaiting_finish:
                s["finish_audio"] += int(0 <= self.clock()-self.last_finish < 5)
                self.awaiting_finish = False
            if self.stop_at is not None:
                if self.clock() - self.stop_at <= 10:
                    s["audio_after_stop"] += 1
                    s["after_check_audio"] += int(self.reply_checked)
                self.stop_at = None
            if self.result_waiting:
                s["tool_result_audio"] += 1
                self.result_waiting = False
            # Estimate queued playback time from v5 mono float32 size. This
            # does not measure the loudspeaker or keep any audio samples.
            encoded = msg["audio"]
            rate = msg.get("sample_rate") or 24000
            if (isinstance(encoded, str) and len(encoded) % 4 == 0
                    and isinstance(rate, int) and 8000 <= rate <= 96000):
                size = len(encoded) // 4 * 3 - (len(encoded) - len(encoded.rstrip("=")))
                if size > 0 and size % 4 == 0:
                    now = self.clock()
                    self.gate.reference.add(encoded,rate,max(now,self.play_until))
                    self.play_until = min(now+12, max(now, self.play_until) + size/(4*rate))
                    s["peak_queue_ms"] = max(s["peak_queue_ms"], round((self.play_until-now)*1000))
            self.idle = 0
            self.speaking = True
            s["audio_out"] += 1
            s["output_during_tool"] += int(bool(self.pending))
            s["speech_during_think"] += int(self.thinking)
        elif kind == "response.spoken.end":
            reason = msg.get("reason")
            if reason == "listen":
                if self.speaking:
                    if (not self.gate.brief and self.gate.activity is not None and self.gate.activity > 14
                            and self.last_input is not None and self.clock()-self.last_input < 1.4):
                        self.await_reply(self.clock())
                    self.record_clear()
                    self.play_until = 0
                    s["yield_events"] += 1
                    if (self.stop_at is None and self.short_at is not None and self.clock() - self.short_at <= 1.6
                            and not self.pending and not self.thinking):
                        self.review_at = self.clock()
                        s["short_yields"] += 1
                self.idle += 1
                s["listen"] += 1
                s["listen_run"] = max(s["listen_run"], self.idle)
            if reason in ("listen", "turn_eos"):
                self.short_at = None
                if reason == "turn_eos":
                    self.review_at = None
                self.speaking = False
                self.gate.reset()

    def panel(self):
        title = "正在回答" if self.speaking else "正在听"
        return ["助手", title, "说出安装需求，或给我看零件和说明书", "随时可以打断、补充或修改要求", "none"]

    @staticmethod
    def reply(cid, text):
        return json.dumps({"type":"input.tool_result", "tool_call_id":cid, "content":text},
                          ensure_ascii=False)

    async def begin(self, cid, valid, upstream, refresh):
        if not cid or self.closed or cid in self.history or cid in self.aborted:
            return
        self.history.add(cid)
        if self.pending or not valid:
            self.stats["tool_rejected"] += 1
            await upstream.send(self.reply(cid, "未启动新测量，请等待当前任务或重新发出指令。"))
            return
        self.pending = cid
        self.stats["tool_started"] += 1
        before = self.stats.copy()
        t0 = self.clock()
        self.task = asyncio.create_task(self.measure(cid, before, t0, upstream, refresh))
        refresh()

    async def measure(self, cid, before, t0, upstream, refresh):
        try:
            await asyncio.sleep(self.seconds)
            if self.closed or self.pending != cid:
                return
            s = self.stats
            s["elapsed_ms"] = round((self.clock() - t0)*1000)
            text = "本次测量用时%d毫秒，收到%d个音频包、%d个视频帧，返回%d个音频片段。" % (
                s["elapsed_ms"], s["audio_in"]-before["audio_in"], s["video_in"]-before["video_in"],
                s["audio_out"]-before["audio_out"])
            if s["tool_yields"] != before["tool_yields"]:
                text = "先遵循用户最新要求，若已换题、要求停下或等待，请勿播报旧测量。" + text
            await upstream.send(self.reply(cid, text))
            s["tool_done"] += 1
            self.result_waiting = True
        except Exception:
            self.stats["tool_send_errors"] += 1
        finally:
            if self.pending == cid:
                self.pending = None
                refresh()

    def abort(self, cid, reason="server"):
        if cid:
            self.aborted.add(cid)
        if self.pending and self.pending == cid:
            self.pending = None
            self.task.cancel()
            self.stats["tool_cancelled"] += 1
            self.stats["cancel_" + reason] += 1

    def stop(self):
        self.closed = True
        self.live.reset()
        self.gate.reference.blocks.clear()
        if self.startup:
            self.startup.cancel()
        self.abort(self.pending, "close")
        self.speaking = self.thinking = False
