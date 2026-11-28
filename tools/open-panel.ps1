$ErrorActionPreference = 'Stop'
$panelUrl = 'http://127.0.0.1:18080/'
$server = 'root@31.76.31.47'
$tunnel = $null

function Test-Panel {
    try {
        $response = Invoke-RestMethod -Uri ($panelUrl + 'api/dbs') -TimeoutSec 2 -UseBasicParsing
        $ids = @($response.dbs | ForEach-Object { $_.id })
        return ($ids -contains 'data/sadmoreee.db') -and ($ids -contains 'data/pump_it_up.db')
    } catch {
        return $false
    }
}

try {
    if (-not (Test-Panel)) {
        $ssh = Get-Command ssh.exe
        $arguments = @(
            '-N', '-T', '-o', 'BatchMode=yes', '-o', 'ExitOnForwardFailure=yes',
            '-o', 'ConnectTimeout=8', '-o', 'ServerAliveInterval=30',
            '-o', 'ServerAliveCountMax=3',
            '-L', '127.0.0.1:18080:127.0.0.1:8080', $server
        )
        $tunnel = Start-Process -FilePath $ssh.Source -ArgumentList $arguments -WindowStyle Hidden -PassThru
        $deadline = (Get-Date).AddSeconds(15)
        while (-not (Test-Panel)) {
            if ($tunnel.HasExited -or (Get-Date) -ge $deadline) {
                throw 'Не удалось открыть SSH-туннель. Проверь подключение к серверу и порт 18080.'
            }
            Start-Sleep -Milliseconds 300
        }
    }
    Start-Process $panelUrl
} catch {
    if ($null -ne $tunnel -and -not $tunnel.HasExited) {
        Stop-Process -Id $tunnel.Id -ErrorAction SilentlyContinue
    }
    Add-Type -AssemblyName System.Windows.Forms
    [void][System.Windows.Forms.MessageBox]::Show($_.Exception.Message, 'Журнал Telegram')
    exit 1
}
