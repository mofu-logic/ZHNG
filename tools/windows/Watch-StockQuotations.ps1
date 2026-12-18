<#!
.SYNOPSIS
  東証の株式相場表PDFをダウンロードフォルダからサーバーへ転送する。

.DESCRIPTION
  ダウンロードフォルダを監視し、東証の株式相場表PDF
  （ファイル名 stq_YYYYMMDD.pdf、作成ツール Pentaho Reporting
  Engine）だけを scp でサーバーの受け取りフォルダへ転送する。
  東証PDFの取得自体は人がブラウザで行う（自動取得はしない）。
  転送に成功したファイルはローカルから削除する。転送に失敗した
  ファイルは残し、次回の走査で再試行する。
  多重起動は名前付きMutexで抑止し、2つ目以降は即終了する
  （-Once でも同じ）。

  鍵交換と scp が通るところまでは事前に済ませておくこと。
  手順は docs/runbook.md「株式相場表の取り込み」を参照。

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\Watch-StockQuotations.ps1
  常駐して監視する（Ctrl+C で終了）。

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\Watch-StockQuotations.ps1 -Once
  1回だけ走査して終了する（動作確認用）。
#>
param(
    [switch]$Once
)

# ============================================================
# 設定（環境に合わせてここを変更する）
# ============================================================
# 監視するフォルダ（ブラウザのダウンロード先）
$WatchFolder = Join-Path $env:USERPROFILE "Downloads"
# 転送先サーバー（SSHのホスト名またはIPアドレス）
$RemoteHost = "ubuntu"
# 転送先のユーザー名
$RemoteUser = "muse"
# 転送先フォルダ（サーバー側ホームからの相対パス。末尾に / を付ける）
$RemoteFolder = "stock-app/quotation-inbox/"
# SSH秘密鍵の場所（鍵交換で作った鍵）
$IdentityFile = Join-Path $env:USERPROFILE ".ssh\id_ed25519"
# 走査の間隔（秒）
$PollSeconds = 15
# ============================================================

$ErrorActionPreference = "Stop"
$FileNamePattern = '^stq_(\d{4})(\d{2})(\d{2})\.pdf$'
$CreatorMarker = "Pentaho Reporting Engine"
# 多重起動抑止用の名前付きMutex（ログオンセッション内）
$MutexName = "Local\ZHNG-Watch-StockQuotations"

function Write-Log([string]$Message) {
    $stamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    Write-Host "[$stamp] $Message"
}

function Test-QuotationPdf([System.IO.FileInfo]$File) {
    # ファイル名の形式と作成ツールで対象PDFを判定する
    if ($File.Name -notmatch $FileNamePattern) { return $false }
    try {
        $bytes = [System.IO.File]::ReadAllBytes($File.FullName)
    } catch {
        return $false  # ダウンロード中などで読めない場合は次回に回す
    }
    $text = [System.Text.Encoding]::ASCII.GetString($bytes)
    return $text.Contains($CreatorMarker)
}

function Test-FileStable([System.IO.FileInfo]$File) {
    # ダウンロード途中のファイルを送らないよう、サイズが安定するまで待つ
    $size1 = $File.Length
    Start-Sleep -Seconds 2
    $File.Refresh()
    return ($File.Length -eq $size1)
}

function Send-QuotationPdf([System.IO.FileInfo]$File) {
    $dest = "${RemoteUser}@${RemoteHost}:${RemoteFolder}"
    Write-Log "転送します: $($File.Name) -> $dest"
    & scp -i $IdentityFile -o BatchMode=yes $File.FullName $dest
    if ($LASTEXITCODE -ne 0) {
        throw "scp が失敗しました（終了コード $LASTEXITCODE）"
    }
    Write-Log "転送しました: $($File.Name)"
}

function Invoke-Scan {
    $files = Get-ChildItem -Path $WatchFolder -Filter "stq_*.pdf" -File `
        -ErrorAction SilentlyContinue
    foreach ($file in $files) {
        if (-not (Test-QuotationPdf $file)) { continue }
        if (-not (Test-FileStable $file)) {
            Write-Log "ダウンロード中のため次回に回します: $($file.Name)"
            continue
        }
        try {
            Send-QuotationPdf $file
        } catch {
            # 1件の失敗で監視を止めない。削除せず次回の走査で再試行する
            Write-Log "転送に失敗しました（削除せず次回再試行）: $($file.Name) / $_"
            continue
        }
        try {
            Remove-Item -LiteralPath $file.FullName
            Write-Log "削除しました: $($file.Name)"
        } catch {
            # 転送自体は成功している。次回走査で再転送
            # （サーバー側の取り込みは冪等）して削除を再試行する
            Write-Log "転送しましたが削除できませんでした（次回再試行）: $($file.Name) / $_"
        }
    }
}

# 多重起動の抑止。タスクスケジューラのログオン時タスクと手動実行が
# 重なっても、2つ目以降（-Once を含む）は走査せず即終了する
$mutex = New-Object System.Threading.Mutex($false, $MutexName)
$mutexAcquired = $false
try {
    try {
        $mutexAcquired = $mutex.WaitOne(0)
    } catch [System.Threading.AbandonedMutexException] {
        # 前回が異常終了して解放されなかった場合。所有権は取得できている
        $mutexAcquired = $true
    }
    if (-not $mutexAcquired) {
        Write-Log "既に起動しています。多重起動を防ぐため終了します。"
        return
    }
    if (-not (Test-Path $WatchFolder)) {
        throw "監視フォルダがありません: $WatchFolder"
    }
    if (-not (Test-Path $IdentityFile)) {
        throw "SSH秘密鍵がありません: $IdentityFile（鍵交換を先に済ませてください）"
    }
    Write-Log "監視を開始します: $WatchFolder -> ${RemoteUser}@${RemoteHost}:${RemoteFolder}"
    while ($true) {
        Invoke-Scan
        if ($Once) { break }
        Start-Sleep -Seconds $PollSeconds
    }
    Write-Log "終了します。"
} finally {
    if ($mutexAcquired) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}
