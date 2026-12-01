param([switch]$NoOpen)

$port = 8010
$deadline = (Get-Date).AddSeconds(40)

while ((Get-Date) -lt $deadline) {
    $client = $null
    try {
        $client = New-Object Net.Sockets.TcpClient
        $client.Connect('127.0.0.1', $port)
        if (-not $NoOpen) {
            Start-Process "http://127.0.0.1:$port/"
        }
        exit 0
    } catch {
        Start-Sleep -Milliseconds 400
    } finally {
        if ($client) { $client.Dispose() }
    }
}

exit 1
