$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false)
$payload = [Console]::In.ReadToEnd() | ConvertFrom-Json
Add-Type -AssemblyName System.Speech
$speech = [System.Speech.Synthesis.SpeechSynthesizer]::new()
$memory = [System.IO.MemoryStream]::new()
try {
    $culture = if ($payload.language -eq 'en') { 'en-US' } else { 'de-DE' }
    $voice = $speech.GetInstalledVoices() | Where-Object { $_.Enabled -and $_.VoiceInfo.Culture.Name -eq $culture } | Select-Object -First 1
    if ($voice) { $speech.SelectVoice($voice.VoiceInfo.Name) }
    $speech.SetOutputToWaveStream($memory)
    if ($payload.includeVisemes) {
        $speechAssembly = [System.Speech.Synthesis.SpeechSynthesizer].Assembly.Location
        Add-Type -TypeDefinition ([string]$payload.visemeSource) -ReferencedAssemblies @('System.dll', 'System.Core.dll', $speechAssembly)
        $visemes = @([CompanionVisemes]::Speak($speech, [string]$payload.text))
    } else {
        $speech.Speak([string]$payload.text)
    }
    $bytes = $memory.ToArray()
    $stdout = [Console]::OpenStandardOutput()
    if ($payload.includeVisemes) {
        $json = @{ audio = [Convert]::ToBase64String($bytes); visemes = $visemes } | ConvertTo-Json -Depth 5 -Compress
        $output = [System.Text.Encoding]::UTF8.GetBytes($json)
        $stdout.Write($output, 0, $output.Length)
    } else {
        $stdout.Write($bytes, 0, $bytes.Length)
    }
    $stdout.Flush()
} finally {
    $speech.Dispose()
    $memory.Dispose()
}
