<#!
.SYNOPSIS
  東証の株式相場表PDFをダウンロードフォルダからサーバーへ転送する。

.DESCRIPTION
  ダウンロードフォルダを監視し、東証の株式相場表PDF
  （ファイル名 stq_YYYYMMDD.pdf、作成ツール Pentaho Reporting
  Engine）だけを scp でサーバーの受け取りフォルダへ転送する。
  東証PDFの取得自体は人がブラウザで行う（自動取得はしない）。
  転送済みのファイルはハッシュで記録し、再転送しない。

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
# 転送済み記録の置き場
$StateFile = Join-Path $env:USERPROFILE ".stock-quotations-sent.json"
# ============================================================

$ErrorActionPreference = "Stop"
$FileNamePattern = '^stq_(\d{4})(\d{2})(\d{2})\.pdf$'
$CreatorMarker = "Pentaho Reporting Engine"

function Write-Log([string]$Message) {
    $stamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    Write-Host "[$stamp] $Message"
}

function Get-SentState {
    if (Test-Path $StateFile) {
        try {
            $json = Get-Content $StateFile -Raw -Encoding UTF8 |
                ConvertFrom-Json
            $state = @{}
            foreach ($prop in $json.PSObject.Properties) {
                $state[$prop.Name] = $prop.Value
            }
            return $state
        } catch {
            Write-Log "転送済み記録を読めませんでした。新規に作り直します: $_"
        }
    }
    return @{}
}

function Save-SentState([hashtable]$State) {
    $State | ConvertTo-Json | Set-Content $StateFile -Encoding UTF8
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

function Invoke-Scan([hashtable]$State) {
    $files = Get-ChildItem -Path $WatchFolder -Filter "stq_*.pdf" -File `
        -ErrorAction SilentlyContinue
    foreach ($file in $files) {
        if (-not (Test-QuotationPdf $file)) { continue }
        $hash = (Get-FileHash $file.FullName -Algorithm SHA256).Hash
        if ($State.ContainsKey($file.Name) -and
                $State[$file.Name] -eq $hash) {
            continue  # 転送済み
        }
        if (-not (Test-FileStable $file)) {
            Write-Log "ダウンロード中のため次回に回します: $($file.Name)"
            continue
        }
        try {
            Send-QuotationPdf $file
            $State[$file.Name] = $hash
            Save-SentState $State
        } catch {
            # 1件の失敗で監視を止めない。次回の走査で再試行する
            Write-Log "転送に失敗しました（次回再試行）: $($file.Name) / $_"
        }
    }
}

if (-not (Test-Path $WatchFolder)) {
    throw "監視フォルダがありません: $WatchFolder"
}
if (-not (Test-Path $IdentityFile)) {
    throw "SSH秘密鍵がありません: $IdentityFile（鍵交換を先に済ませてください）"
}

$state = Get-SentState
Write-Log "監視を開始します: $WatchFolder -> ${RemoteUser}@${RemoteHost}:${RemoteFolder}"
while ($true) {
    Invoke-Scan $state
    if ($Once) { break }
    Start-Sleep -Seconds $PollSeconds
}
Write-Log "終了します。"
