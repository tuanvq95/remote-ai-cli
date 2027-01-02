<#
.SYNOPSIS
  Gửi thử như tab Claude của All-in-One: đọc danh sách, tạo một cuộc chat, chờ câu trả lời.
.EXAMPLE
  .\scripts\client-smoke.ps1 -Url https://script.google.com/macros/s/.../exec
.NOTES
  Mã CLIENT_TOKEN được hỏi ở lời nhắc ẩn, không in ra và không nằm trong lịch sử lệnh.
#>
param(
    [Parameter(Mandatory = $true)][uri]$Url,
    [string]$Project,
    [ValidateSet('claude', 'codex')][string]$Provider = 'claude',
    [securestring]$ClientToken
)

$ErrorActionPreference = 'Stop'
$PollSeconds = 4
$TimeoutSeconds = 180
$Expected = 'RAI_SMOKE_OK'

if ($Url.Scheme -ne 'https' -and -not $Url.IsLoopback) { throw 'URL phải bắt đầu bằng https://' }
if (-not $ClientToken) { $ClientToken = Read-Host 'CLIENT_TOKEN (Script properties)' -AsSecureString }
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

$script:times = @{ changed = @(); unchanged = @(); submit = @() }

function Read-Answer([Net.HttpWebRequest]$Request) {
    $response = $Request.GetResponse()
    try {
        $code = [int]$response.StatusCode
        if ($code -ge 300 -and $code -lt 400) { return [uri]::new($Request.RequestUri, $response.Headers['Location']) }
        $reader = [IO.StreamReader]::new($response.GetResponseStream(), [Text.Encoding]::UTF8)
        return $reader.ReadToEnd()
    } finally { $response.Close() }
}

function New-Request([uri]$Target, [string]$Method) {
    $request = [Net.WebRequest]::CreateHttp($Target)
    $request.Method = $Method
    $request.Timeout = 60000
    # Redirects are followed by hand, so the token is only ever sent to $Url.
    $request.AllowAutoRedirect = $false
    return $request
}

function Invoke-Client([hashtable]$Body) {
    $Body.token = [pscredential]::new('client', $ClientToken).GetNetworkCredential().Password
    $bytes = [Text.Encoding]::UTF8.GetBytes(($Body | ConvertTo-Json -Compress -Depth 5))
    $watch = [Diagnostics.Stopwatch]::StartNew()
    $request = New-Request $Url 'POST'
    $request.ContentType = 'application/json'
    $stream = $request.GetRequestStream()
    try { $stream.Write($bytes, 0, $bytes.Length) } finally { $stream.Close() }
    $answer = Read-Answer $request
    for ($i = 0; $answer -is [uri] -and $i -lt 5; $i++) { $answer = Read-Answer (New-Request $answer 'GET') }
    $ms = $watch.ElapsedMilliseconds

    try { $reply = $answer | ConvertFrom-Json } catch {
        throw 'Web App không trả JSON. Kiểm tra URL /exec và mục Who has access: Anyone.'
    }
    if (-not $reply.success) { throw ('Web App từ chối {0}: {1}' -f $Body.action, $reply.error) }
    $kind = if ($Body.action -eq 'submit') { 'submit' } elseif ($reply.unchanged) { 'unchanged' } else { 'changed' }
    $script:times[$kind] += $ms
    Write-Host ('{0,6} ms  {1}' -f $ms, $kind) -ForegroundColor DarkGray
    return $reply
}

function Write-Average([string]$Label, [string]$Kind) {
    $values = $script:times[$Kind]
    if (-not $values.Count) { return }
    $average = ($values | Measure-Object -Average).Average
    Write-Host ('{0}: trung bình {1:N0} ms / {2} lần' -f $Label, $average, $values.Count)
}

$problem = ''
$sent = $null
try {
    $view = Invoke-Client @{ action = 'view'; session_id = ''; since = 0 }
    $contact = if ($view.last_contact) { $view.last_contact } else { 'chưa có' }
    Write-Host ('AI Server liên lạc lần cuối: {0} (giờ Web App: {1})' -f $contact, $view.server_time)
    Write-Host ('Dự án: {0}' -f (@($view.projects | ForEach-Object { $_.project_id }) -join ', '))
    $null = Invoke-Client @{ action = 'view'; session_id = ''; since = $view.rev }
    if (-not $Project) { $Project = (Read-Host 'Dự án dùng để thử').Trim() }

    $order = @{
        action      = 'submit'
        command_id  = 'smoke-' + [guid]::NewGuid().ToString('N')
        text        = "Chỉ trả lời $Expected"
        new_session = @{ project_id = $Project; provider = $Provider; title = 'Thử kết nối' }
    }
    $sent = Invoke-Client $order
    $again = Invoke-Client $order
    if (-not $again.duplicate) { throw 'Gửi lại cùng command_id đã tạo lệnh thứ hai.' }

    $since = 0
    $status = $sent.status
    $answer = ''
    $watch = [Diagnostics.Stopwatch]::StartNew()
    while ($status -notin 'DONE', 'FAILED' -and $watch.Elapsed.TotalSeconds -lt $TimeoutSeconds) {
        Start-Sleep -Seconds $PollSeconds
        $view = Invoke-Client @{ action = 'view'; session_id = $sent.session_id; since = $since }
        $since = $view.rev
        if ($view.unchanged) { continue }
        foreach ($output in $view.outputs) {
            if ($output.command_id -eq $sent.command_id) { $answer += $output.content }
        }
        foreach ($command in $view.commands) {
            if ($command.status -eq 'FAILED' -and -not $problem) { $problem = $command.reply }
            if ($command.command_id -ne $sent.command_id) { continue }
            if ($command.status -ne $status) { Write-Host ('Lệnh: {0} -> {1}' -f $status, $command.status) }
            $status = $command.status
        }
    }
    Write-Host ('Trả lời sau {0:N0} giây: {1}' -f $watch.Elapsed.TotalSeconds, $answer)
    if ($status -eq 'DONE' -and $answer -notlike "*$Expected*") { $problem = 'Lệnh xong nhưng không có câu trả lời mong đợi.' }
    if ($status -notin 'DONE', 'FAILED') { $problem = "Quá $TimeoutSeconds giây, lệnh vẫn là $status. AI Server có đang chạy không?" }
} catch {
    $problem = $_.Exception.Message
}

if ($sent) {
    # Leaves no open chat on the AI server
    try {
        $null = Invoke-Client @{ action = 'submit'; command_id = 'smoke-' + [guid]::NewGuid().ToString('N'); session_id = $sent.session_id; text = '/end' }
    } catch { Write-Host ('Chưa đóng được cuộc chat thử: {0}' -f $_.Exception.Message) -ForegroundColor Yellow }
}

Write-Average 'view không đổi' 'unchanged'
Write-Average 'view có đổi' 'changed'
Write-Average 'submit' 'submit'
if ($problem) { Write-Host "FAIL: $problem" -ForegroundColor Red; exit 1 }
Write-Host 'PASS' -ForegroundColor Green
exit 0
