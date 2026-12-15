"""タイムゾーンの定義。

環境変数にも DB にも依存しない。本体DBの接続情報を持たない
サービス（analysis-index）からも import できるよう、DATABASE_URL を
読む app.config から切り離してここに置く。値の「正」はここだけ。
"""

from zoneinfo import ZoneInfo

JST = ZoneInfo("Asia/Tokyo")
