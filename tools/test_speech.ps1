# Windows only. Synthesize into memory, never the speaker or a recording.
param([switch]$ComparePrevious, [switch]$Quiet, [switch]$Mixed)
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Speech
$synth = [System.Speech.Synthesis.SpeechSynthesizer]::new()
$format = [System.Speech.AudioFormat.SpeechAudioFormatInfo]::new(16000,
    [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,
    [System.Speech.AudioFormat.AudioChannel]::Mono)
$check = @'
import base64,json,random,sys
from array import array
if sys.argv[1]=="True":
    from pathlib import Path
    previous = Path("../../preview-1.2.6/ominicoach")
    if not (previous/"duplex.py").is_file(): raise ValueError("Missing 1.2.6")
    sys.path.insert(0,str(previous.resolve()))
from duplex import Duplex
seen=set()
for line in sys.stdin:
    voice,case,pcm=json.loads(line)
    if (case,pcm) in seen: continue
    seen.add((case,pcm))
    samples=array("h",base64.b64decode(pcm))
    peak=max(map(abs,samples))
    if not peak: raise ValueError("No synthesis")
    scales = (.015,.025,.04,.06) if sys.argv[2]=="True" else (.06,.12,.24)
    for scale in scales:
        raw=array("h",(round(v*scale*32767/peak) for v in samples)).tobytes()
        if case=="spaced":
            # Insert 240 ms at a low-energy point between the middle syllables.
            edge=max(i for i,v in enumerate(samples) if abs(v)>.05*peak)
            cut=min(range(int(edge*.45),int(edge*.72),160),
                    key=lambda i:sum(abs(v) for v in samples[i:i+160]))
            raw=raw[:cut*2]+bytes(7680)+raw[cut*2:]
        if sys.argv[3]=="True":
            # Offset frame boundaries by 7 ms and add quiet, repeatable hiss.
            rng=random.Random(127)
            raw=array("h",(v+rng.randint(-28,28) for v in array("h",bytes(224)+raw))).tobytes()
        now=[0.]
        player=Duplex(clock=lambda:now[0])
        player.speaking=True
        result="miss"
        for i in range(0,len(raw)-639,640):
            now[0]=(i+640)/32000
            if player.live_interrupt(raw[i:i+640],False):
                path = ("quiet" if getattr(player.live,"quiet",False) else
                        "voiced" if player.live.voiced else "strong")
                result=f"{round(now[0]*1000)}ms {path}"
                break
        print(voice,case,scale,result)
'@
Push-Location (Split-Path $PSScriptRoot -Parent)
try {
    $voices = @($synth.GetInstalledVoices() | Where-Object {
        $_.Enabled -and $_.VoiceInfo.Culture.Name -eq "zh-CN"
    })
    if (-not $voices.Count) {throw "No offline Mandarin voice"}
    $voices | ForEach-Object {
        $synth.SelectVoice($_.VoiceInfo.Name)
        foreach ($case in @("switch","brief","wait","spaced","yes")) {
            $text = @{switch="讲个笑话";brief="嗯";wait="等一下，先听我说";spaced="讲个笑话";yes="对"}[$case]
            $stream = [System.IO.MemoryStream]::new()
            try {
                $synth.SetOutputToAudioStream($stream,$format)
                $synth.Speak($text)
                ConvertTo-Json -Compress -InputObject @($synth.Voice.Name,$case,[Convert]::ToBase64String($stream.ToArray()))
            } finally {
                $synth.SetOutputToNull()
                $stream.Dispose()
            }
        }
    } | python -X utf8 -B -c $check $ComparePrevious.IsPresent $Quiet.IsPresent $Mixed.IsPresent
    if ($LASTEXITCODE) {throw "Offline replay failed"}
} finally {
    $synth.Dispose()
    Pop-Location
}
