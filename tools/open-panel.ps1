$ErrorActionPreference = 'Stop'
$panelUrl = 'http://127.0.0.1:18080/'
$server = 'root@31.76.31.47'
$browserJob = $null
try {
    $ssh = Get-Command ssh.exe
    $arguments = @(
        '-N', '-T', '-o', 'BatchMode=yes', '-o', 'ExitOnForwardFailure=yes',
        '-o', 'ConnectTimeout=8', '-o', 'ServerAliveInterval=30',
        '-o', 'ServerAliveCountMax=3',
        '-L', '127.0.0.1:18080:127.0.0.1:8080', $server
    )
    if (Get-NetTCPConnection -LocalAddress '127.0.0.1' -LocalPort 18080 -State Listen -ErrorAction SilentlyContinue) {
        throw 'Порт 18080 уже занят. Закрой другое окно запуска панели и попробуй ещё раз.'
    }

    $browserJob = Start-Job -ArgumentList $panelUrl -ScriptBlock {
        param($url)
        $deadline = (Get-Date).AddSeconds(15)
        while ((Get-Date) -lt $deadline) {
            try {
                $response = Invoke-RestMethod -Uri ($url + 'api/dbs') -TimeoutSec 2 -UseBasicParsing
                if (@($response.dbs).Count -gt 0) {
                    Start-Process $url
                    return
                }
            } catch {
                # SSH may still be negotiating the connection.
            }
            Start-Sleep -Milliseconds 300
        }
    }

    Write-Host "Панель: $panelUrl"
    Write-Host 'Чтобы остановить туннель, закрой это окно или нажми Ctrl+C.'
    # Run SSH in this console so closing the window terminates the tunnel.
    & $ssh.Source @arguments
    exit $LASTEXITCODE
} catch {
    Write-Host $_.Exception.Message -ForegroundColor Red
    exit 1
} finally {
    if ($null -ne $browserJob) {
        Remove-Job -Job $browserJob -Force -ErrorAction SilentlyContinue
    }
}
