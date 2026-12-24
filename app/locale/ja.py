"""Japanese texts: English text -> Japanese. A missing entry is shown in English.

Terms used throughout, so a reviewer can change one choice everywhere:
  vehicle 機体, flight フライト, upload アップロード, token トークン, ground station 地上局 (GCS), sign in ログイン,
  autopilot オートパイロット, firmware ファームウェア, processor 処理プログラム.
Entries marked CHECK are the ones I am least sure about."""

MESSAGES = {
    # --- top bar
    "Dashboard": "ダッシュボード", "Flights": "フライト", "Files": "ファイル", "Vehicles": "機体", "Upload": "アップロード",
    "Admin": "管理", "Logs": "ログ", "Sign in": "ログイン", "Sign out": "ログアウト", "Language": "言語", "Apply": "適用",

    # --- periods and filters
    "Show": "表示", "Last 24 hours": "過去24時間", "Last 7 days": "過去7日間", "Last 30 days": "過去30日間", "All time": "全期間",
    "From": "開始日", "To": "終了日", "Filter": "絞り込み", "Clear": "解除",

    # --- dashboard
    "Flight time": "飛行時間", "Distance": "距離", "Vehicles flown": "飛行した機体", "Files uploaded": "アップロードされたファイル",
    "Being processed": "処理中", "Needs attention": "要確認",
    "{n} pending vehicle": "保留中の機体が{n}台", "{n} pending vehicles": "保留中の機体が{n}台",
    "named and created by a person, or merged once its autopilot is recognised.":
        "名前を付けて作成するか、オートパイロットが特定された時点で統合されます。",
    "New autopilot on": "新しいオートパイロット:", "first seen {when}": "初回確認 {when}",
    "{n} file needs a flight assigned": "フライトの割り当てが必要なファイルが{n}件",
    "{n} files need a flight assigned": "フライトの割り当てが必要なファイルが{n}件",
    "open one and use Edit or New flight # beside Flight.": "ファイルを開き、「フライト」の横の「編集」または「新規フライト番号」を使います。",
    "{n} processing job failed in this period": "この期間に失敗した処理ジョブが{n}件",
    "{n} processing jobs failed in this period": "この期間に失敗した処理ジョブが{n}件",
    "see Admin": "管理ページを見る",
    "flown or uploaded in this period": "この期間に飛行またはアップロードされたもの",
    "uploaded in this period": "この期間にアップロードされたもの",
    "No flights in this period.": "この期間のフライトはありません。",
    "No files uploaded in this period.": "この期間にアップロードされたファイルはありません。",
    "No vehicles flew in this period.": "この期間に飛行した機体はありません。",

    # --- live
    "Live": "ライブ", "connected to the support proxy in the last minute": "過去1分以内にサポートプロキシへ接続",
    "Vehicle": "機体", "Status": "状態", "Last known position": "最後に確認された位置", "Video": "映像",
    "GCS connection": "GCS接続", "Online": "オンライン", "Offline {n} s ago": "{n}秒前にオフライン",
    "Show on OpenStreetMap": "OpenStreetMapで表示", "none yet": "まだありません",
    "Watch live": "ライブ映像を見る", "Open in viewer": "ビューアで開く",
    "Watch live: sign in with port {port}": "ライブ映像: ポート{port}でログイン",
    "Watch live: sign in with port {port} and the passphrase": "ライブ映像: ポート{port}とパスフレーズでログイン",
    "host": "ホスト", "UDPCl port": "UDPClポート", "passphrase": "パスフレーズ", "ask an administrator": "管理者に問い合わせてください",

    # --- flights
    "Click a flight (or use ↑ ↓) to see its track and files below.": "フライトをクリック(または ↑ ↓ キー)すると、航跡とファイルが下に表示されます。",
    "No flights yet. Upload a .bin or .tlog and it will appear here once processed.":
        "フライトはまだありません。.bin または .tlog をアップロードすると、処理後にここに表示されます。",
    "Duration": "飛行時間", "distance": "距離",
    "Share flight link": "フライトの共有リンク", "valid for {hours} h": "{hours}時間有効", "Copy": "コピー", "Copied": "コピーしました",
    "No track recorded for this flight.": "このフライトの航跡は記録されていません。", "Drag to resize the map": "ドラッグして地図の大きさを変更", "No files attached yet.": "添付ファイルはまだありません。",
    "Photos": "写真", "back to flight": "フライトに戻る", "no thumbnail yet": "サムネイルはまだありません",
    "No photos for this flight.": "このフライトの写真はありません。",
    "File": "ファイル", "Size": "サイズ", "Street map": "地図", "Satellite": "航空写真", "Terrain": "地形図",

    # --- files
    "Every file of every vehicle, newest upload first. Type in a box above a column to filter; - finds the empty ones (for example, files with no flight). Click a row to see and edit its vehicle, folder and flight, and use ↑ ↓ to move between files.":
        "すべての機体のすべてのファイルを、新しいアップロード順に表示します。列の上の欄に入力すると絞り込めます。「-」と入力すると空欄のもの(たとえばフライトのないファイル)が見つかります。行をクリックすると機体・フォルダ・フライトを確認・編集でき、↑ ↓ キーでファイル間を移動できます。",
    "Hide derived files": "派生ファイルを隠す", "Show derived files": "派生ファイルを表示",
    "hide derived files": "派生ファイルを隠す", "show derived files": "派生ファイルを表示",
    "No files yet.": "ファイルはまだありません。", "No files here.": "ここにファイルはありません。", "No flights yet.": "フライトはまだありません。",
    "Open": "開く", "Download": "ダウンロード", "Share link": "共有リンク", "Delete": "削除",
    "Delete {name} and anything derived from it? This cannot be undone.": "{name} と、そこから作られたものをすべて削除しますか？ この操作は元に戻せません。",
    "File Type": "ファイル種別", "Folder": "フォルダ", "Flight": "フライト", "Uploaded": "アップロード日時",
    "(new vehicle…)": "(新しい機体…)", "new vehicle name": "新しい機体の名前", "(top level)": "(最上位)", "none": "なし",
    "Flight #{n}": "フライト #{n}", "That file has changed. Reload the page.": "ファイルが変更されました。ページを再読み込みしてください。", "Edit; a new flight number is chosen when you save": "編集します。新しいフライト番号は保存時に決まります",
    "New flight #": "新規フライト番号",
    "Any number works; one that does not exist yet is created. Blank = no flight.": "どの番号でも構いません。まだない番号は新しく作られます。空欄 = フライトなし。",
    "unknown": "不明", "No flight was created from this log": "このログからはフライトが作成されませんでした",
    "no GPS fix, e.g. a bench or indoor log": "GPSが測位されていません。たとえば机上や屋内のログ", "Everything above was read from the log itself.": "上の内容はすべてログ自体から読み取ったものです。",
    "Processing": "処理", "Re-run": "再実行", "No processing is planned for this file.": "このファイルに予定されている処理はありません。",
    "queued": "待機中", "running": "実行中", "done": "完了", "failed": "失敗", "stale": "古い結果", "processing": "処理中", "processed": "処理済み",
    "Type": "種類", "Date": "日付", "Filename": "ファイル名", "Flight date": "飛行日", "Total flight time": "合計飛行時間", "Total distance": "合計距離", "Location": "位置",
    "Autopilot": "オートパイロット", "Firmware": "ファームウェア",
    "Job queued again.": "ジョブを再度キューに入れました。", "That processor no longer exists or is disabled.": "その処理プログラムはもう存在しないか、無効になっています。",
    "File deleted.": "ファイルを削除しました。", "Saved.": "保存しました。",

    # --- vehicles
    "Add vehicle": "機体を追加", "Create": "作成", "Name": "名前", "(learn from first log)": "(最初のログから判別)", "(unknown)": "(不明)",
    "The name is also the camera’s “Folder” setting.": "この名前は、カメラの「フォルダ」設定にも使います。", "No vehicles yet.": "機体はまだありません。",
    "pending": "保留中",
    "This vehicle was created automatically by an upload. Merge with an existing vehicle or create a new one below.":
        "この機体はアップロードにより自動的に作成されました。既存の機体に統合するか、下で新しい機体を作成してください。",
    "Existing vehicle": "既存の機体", "Merge with existing vehicle": "既存の機体に統合", "Vehicle name": "機体名", "Create vehicle": "機体を作成",
    "An autopilot of this vehicle has also flown": "この機体のオートパイロットは次の機体でも飛行しています:",
    "Is it the same vehicle under two names?": "同じ機体が2つの名前で登録されていませんか？",
    "Update vehicle picture": "機体の画像を更新", "Replace picture": "画像を置き換え", "Upload picture": "画像をアップロード", "Remove picture": "画像を削除",
    "Notes": "メモ", "Last flight": "最終飛行", "Last location": "最後の位置", "Autopilots": "オートパイロット", "last seen": "最終確認",
    "none yet — read from the board/CPU id in a flight controller .bin log (logs from the camera do not have one)":
        "まだありません — フライトコントローラの .bin ログのボード/CPU IDから読み取ります(カメラのログにはありません)",
    "Cloud Upload Settings": "クラウドアップロード設定", "Server URL": "サーバーURL", "subfolders allowed, e.g.": "サブフォルダも使えます。例:",
    "Token": "トークン", "one of the tokens below (shown once when created)": "下のトークンのいずれか(作成時に一度だけ表示されます)",
    "Token label": "トークンのラベル", "Created": "作成日時", "Last used": "最終使用", "revoked": "無効", "active": "有効", "Revoke": "無効にする",
    "No tokens.": "トークンはありません。", "Label": "ラベル", "Create upload token": "アップロードトークンを作成",
    "New upload token — copy it now, it will not be shown again:": "新しいアップロードトークンです。今すぐコピーしてください。再表示はされません:",
    "Select a vehicle above to see its details.": "上で機体を選ぶと、詳細が表示されます。",
    "Create the vehicle first, then its SupportProxy link.": "先に機体を作成してから、そのSupportProxyリンクを作成してください。",
    "Moved everything from {name} into {dest}.": "{name} のすべてを {dest} に移しました。",
    "Only a pending vehicle can be merged, into a different confirmed vehicle.": "統合できるのは、保留中の機体を別の確定済みの機体へのみです。",
    "{name} has upload tokens; remove them before merging.": "{name} にはアップロードトークンがあります。統合する前に削除してください。",
    "{name} is still receiving an upload; try again when it has finished.": "{name} はまだアップロードを受信中です。完了してからもう一度お試しください。",
    "{name} is now a confirmed vehicle. Use “{name}” as the camera’s Folder setting.": "{name} を確定済みの機体にしました。カメラの「フォルダ」設定には「{name}」を使ってください。",
    "Renamed. Update the Folder setting on the camera too.": "名前を変更しました。カメラの「フォルダ」設定も更新してください。",
    "That picture is larger than 10 MB.": "その画像は10 MBを超えています。",
    "That file is not a picture we can read (use JPEG, PNG, WebP or GIF).": "そのファイルは読み取れる画像ではありません(JPEG、PNG、WebP、GIFを使ってください)。",
    "Invalid vehicle name.": "機体名が正しくありません。", "Vehicle name is invalid or already exists.": "機体名が正しくないか、すでに存在します。",

    # --- support link
    "Support link": "サポートリンク", "Camera settings": "カメラの設定", "Proxy host": "プロキシのホスト", "MAVLink port": "MAVLinkポート",
    "MAVLink signing": "MAVLink署名", "on": "オン",
    "Video 1 port": "映像1のポート", "Video 2 port": "映像2のポート", "Raw thermal port": "生の熱画像のポート",
    "As camera.ini text": "camera.ini形式のテキスト", "Open support proxy": "サポートプロキシを開く", "Remove link": "リンクを削除",
    "Sign in with port {port} and the passphrase": "ポート{port}とパスフレーズでログインします",
    "Remove the SupportProxy link? A camera using it will stop connecting.": "SupportProxyリンクを削除しますか？ このリンクを使っているカメラは接続できなくなります。",
    "Create support link": "サポートリンクを作成", "none yet — ask an administrator": "まだありません — 管理者に依頼してください",
    "SupportProxy link created for {name}.": "{name} のSupportProxyリンクを作成しました。",
    "SupportProxy link removed. A camera still using it will no longer connect.": "SupportProxyリンクを削除しました。まだこのリンクを使っているカメラは接続できなくなります。",
    "The SupportProxy link was not created: {e}": "SupportProxyリンクを作成できませんでした: {e}", "The SupportProxy link was not removed: {e}": "SupportProxyリンクを削除できませんでした: {e}",

    # --- admin
    "Users": "ユーザー", "Add user": "ユーザーを追加", "Email": "メール", "Add": "追加",
    "They can then sign in with their identity provider. Sign-up policy:": "追加後、そのユーザーはIDプロバイダでログインできます。登録ポリシー:",
    "No users yet.": "ユーザーはまだいません。", "Upload tokens for any vehicle": "どの機体にも使えるアップロードトークン",
    "A token tied to one vehicle (see the Vehicles page) can only upload to that vehicle. These can upload for any folder name: a name we have not seen creates a pending vehicle that appears on the dashboard until someone confirms it.":
        "1台の機体に紐付いたトークン(「機体」ページ参照)は、その機体にしかアップロードできません。ここのトークンは任意のフォルダ名でアップロードでき、未知の名前は保留中の機体として作られ、誰かが確定するまでダッシュボードに表示されます。",
    "Processors": "処理プログラム", "Matches": "対象", "Class": "区分", "Source": "提供元", "Jobs": "ジョブ", "Last run": "最終実行", "Last error": "最後のエラー",
    "heavy jobs disabled": "重い処理は無効", "disabled by an empty file in /data/processors": "/data/processors の空のファイルにより無効",
    "Storage": "ストレージ", "Kind": "種別", "Retention": "保存期間", "{n} days": "{n}日", "forever": "無期限", "Backend:": "バックエンド:",
    "disk: {used} used of {total} ({free} free)": "ディスク: {total}のうち{used}を使用(空き{free})",
    "Retention is set with APCLOUD_RETENTION_VIDEO_DAYS etc. (0 = keep forever).": "保存期間は APCLOUD_RETENTION_VIDEO_DAYS などで設定します(0 = 無期限)。",
    "Role": "権限", "admin: everything · member: upload and edit · viewer: look only": "admin: すべて · member: アップロードと編集 · viewer: 閲覧のみ",
    "Sign-in": "ログイン", "invited, not signed in yet": "招待済み、まだログインしていません", "Added": "追加日",
    "Enter a valid email and role.": "正しいメールアドレスと権限を入力してください。", "That email already has an account.": "そのメールアドレスのアカウントはすでにあります。",
    "{email} can now sign in as {role}.": "{email} は {role} としてログインできるようになりました。", "You cannot demote yourself.": "自分自身の権限を下げることはできません。",
    "Saved. New sign-ins use these settings now; people already signed in stay signed in.": "保存しました。以後のログインにはこの設定が使われます。すでにログイン中のユーザーはそのままです。",
    "Now using the settings from the server's environment again.": "サーバー環境の設定を再び使っています。",

    # --- sign-in setup
    "Flight logs, telemetry, video and photos for ArduPilot vehicles.": "ArduPilot機体のフライトログ、テレメトリ、映像、写真。",
    "This server has not been set up yet.": "このサーバーはまだ設定されていません。",
    "If you installed it, run this on the server to get your one-time setup link, then open the link:":
        "ご自身でインストールした場合は、サーバーで次のコマンドを実行して1回限りの設定リンクを表示し、そのリンクを開いてください:",
    "With Docker:": "Docker の場合:",
    "Otherwise, ask the administrator of this server.": "そうでない場合は、このサーバーの管理者に依頼してください。",
    "Set up sign-in": "ログインの設定",
    "This server needs to know how people sign in. Enter the client ID and secret from your Google Cloud Console, then you sign in and become the administrator.":
        "このサーバーには、ユーザーのログイン方法を設定する必要があります。Google Cloud ConsoleのクライアントIDとシークレットを入力し、ログインすると管理者になります。",
    "People sign in with their Google account (or another OpenID Connect provider). To register this server with Google, follow “Registering a Google OAuth client” in the README, using this redirect URI:":
        "ユーザーはGoogleアカウント(または別のOpenID Connectプロバイダ)でログインします。このサーバーをGoogleに登録するには、READMEの「Google OAuthクライアントの登録」に従い、次のリダイレクトURIを使ってください:",
    "Currently:": "現在:", "using the settings saved on this page.": "このページに保存した設定を使用中です。",
    "using the server's environment settings (APCLOUD_OIDC_*).": "サーバー環境の設定(APCLOUD_OIDC_*)を使用中です。", "Client ID": "クライアントID",
    "no client ID and secret saved yet.": "クライアントIDとシークレットはまだ保存されていません。", "Client secret": "クライアントシークレット",
    "saved: leave blank to keep it": "保存済み: 空欄のままにすると変更しません", "It is stored encrypted and never shown again.": "暗号化して保存され、再表示されません。",
    "Provider (Google unless you changed it)": "プロバイダ(変更しない限りGoogle)", "Provider address": "プロバイダのアドレス",
    "Another OpenID Connect provider's address, or github. People are recognised by provider and account: changing the provider means everyone is a new person and needs inviting again.":
        "別のOpenID Connectプロバイダのアドレス、または github。ユーザーはプロバイダとアカウントで識別されます。プロバイダを変更すると全員が新規ユーザーとなり、再度の招待が必要です。",
    "Save": "保存", "Cancel": "キャンセル", "Edit": "編集",
    "Go back to the settings in the server environment?": "サーバー環境の設定に戻しますか？", "Use the environment settings again": "環境の設定を再び使う",

    # --- logs
    "Log": "ログ", "Web server": "Webサーバー", "Worker (processing)": "ワーカー(処理)", "Processing jobs": "処理ジョブ",
    "Support proxy certificate check": "サポートプロキシの証明書チェック", "Refresh": "更新", "The newest lines, up to 500.": "新しい順に最大500行を表示します。",

    # --- upload page
    "Files go into the vehicle {name}.": "ファイルは機体「{name}」に保存されます。",
    "You choose the vehicle afterwards: logs are matched to a vehicle by their autopilot when it is known, otherwise you name a new one below.":
        "機体は後で選びます。ログは、オートパイロットが既知であればそれで機体と照合され、そうでなければ下で新しい機体に名前を付けます。",
    "Uploads use the standard tus resumable protocol, as the cameras do: after a dropout pick the same file again and it continues.":
        "アップロードにはカメラと同じ標準のtus再開可能プロトコルを使います。通信が途切れたら同じファイルをもう一度選ぶと、続きから再開します。",
    "Uploaded files": "アップロードしたファイル",
    "Logs are processed once uploaded. Click a file to see what was found in it and to set its vehicle, folder and flight.":
        "ログはアップロード後に処理されます。ファイルをクリックすると、見つかった内容の確認と、機体・フォルダ・フライトの設定ができます。",
    "hashing…": "ハッシュを計算中…", "already stored": "保存済み", "uploaded": "アップロード完了", "FAILED": "失敗", "Nothing uploaded yet.": "まだ何もアップロードされていません。",

    # --- browser scripts
    "filter": "絞り込み", "Nothing to show": "表示するものがありません", "Could not load the details.": "詳細を読み込めませんでした。",
}
