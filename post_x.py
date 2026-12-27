import json
import os
import time
import requests
from datetime import datetime
from googleapiclient.discovery import build
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from google import genai
from google.genai import types
from requests_oauthlib import OAuth1

DRIVE_FOLDER_ID = os.environ["DRIVE_FOLDER_ID"]
DRIVE_POSTED_X_FOLDER_ID = os.environ["DRIVE_POSTED_X_FOLDER_ID"]
DRIVE_POSTED_THREADS_FOLDER_ID = os.environ["DRIVE_POSTED_THREADS_FOLDER_ID"]
X_API_KEY = os.environ["X_API_KEY"]
X_API_SECRET = os.environ["X_API_SECRET"]
X_ACCESS_TOKEN = os.environ["X_ACCESS_TOKEN"]
X_ACCESS_TOKEN_SECRET = os.environ["X_ACCESS_TOKEN_SECRET"]

PROMPT = """この犬の写真を見て、Xに投稿する文章を日本語で1つ書いてください。
犬は「ぽてぽて」という名前の、白いポメラニアンとシーズーのミックスです。

考え方：
- 写真の説明ではなく、写真への「発見」か「ツッコミ」を書く
- 読者が文を読んでから写真を見て「たしかに」と思える一言にする
- おしゃれでシュールなトーン。ただし毎回同じ言い回しにしない

手順（頭の中で行い、出力は最終文のみ）：
1. 写真の中で他の写真と違う点（姿勢、表情、場所、物、毛の状態、体の比率など）を3つ拾う
2. 下の型から写真に最も合うものを1つ選ぶ。型の指定がある場合はそれに従う
3. 候補を5つ作り、「この写真でしか言えない文か」で選び直す

型：
A. 見立て：見た目を別の物・食べ物・生き物・職業に例えて名付ける
B. ツッコミ：飼い主目線で短く言い切る。「〜すぎる」「〜がおかしい」などの誇張
C. セリフ：ぽてぽて本人の一言。少し真面目な口調。鍵括弧で囲む
D. 詩的命題：犬一般についての断定的な考えを1文で。情景描写はしない
E. 状況報告：写真から確実に分かる行動や状況だけを、淡々と報告する

良い例：
- 充電が切れた毛布です
- この家の警備員、寝ています
- 顔だけ先に帰宅しました
- 「会議は、毛の量で決まります」
- 犬は謝らない。ただ、近くに座る
- 階段の真ん中を占拠しています

悪い例（こういう文は書かない）：
- 眠りについた毛玉。その穏やかな寝息が部屋を和らげる
- 無垢な瞳が見つめる先に、どんな世界が広がっているのだろう
- 小さな命、大きな存在

ルール：
- 絵文字は一切使わない
- 感嘆符（！）や過剰な句読点を避ける
- 「かわいい」「癒される」などの陳腐な表現は使わない
- 本文は1行・15〜30文字程度。型Dのみ短い2文まで可
- 犬の名前「ぽてぽて」は3回に1回程度だけ入れる
- 文末にハッシュタグを1つだけ付ける：#ポメズー
- 禁止表現：毛玉、小宇宙、無垢な瞳、静かな午後、小さな命、大きな愛・夢・存在、無限の〜、その瞳に映る〜、まるで〜のようだ
- 写真に写っていない事実（場所名、行事、他者の行動、体調や年齢）を創作しない
- 直近の投稿文が渡された場合は、同じ型・言い回し・比喩を繰り返さない
- 文章のみ返答してください"""


def get_creds():
    creds = Credentials(
        token=None,
        refresh_token=os.environ["GOOGLE_REFRESH_TOKEN"],
        client_id=os.environ["GOOGLE_CLIENT_ID"],
        client_secret=os.environ["GOOGLE_CLIENT_SECRET"],
        token_uri="https://oauth2.googleapis.com/token",
        scopes=["https://www.googleapis.com/auth/drive"]
    )
    creds.refresh(Request())
    return creds


def get_drive_client(creds):
    return build("drive", "v3", credentials=creds)


def download_next_photo(drive):
    posted_res = drive.files().list(
        q="'" + DRIVE_POSTED_X_FOLDER_ID + "' in parents and trashed=false",
        fields="files(name)", pageSize=1000
    ).execute()
    posted_basenames = {os.path.splitext(f["name"])[0].lower() for f in posted_res.get("files", [])}

    results = drive.files().list(
        q="'" + DRIVE_FOLDER_ID + "' in parents and mimeType contains 'image/' and trashed=false",
        fields="files(id, name)", pageSize=100, orderBy="createdTime"
    ).execute()

    file = next(
        (f for f in results.get("files", []) if os.path.splitext(f["name"])[0].lower() not in posted_basenames),
        None
    )
    if not file:
        print("投稿できる写真がありません")
        return None

    content = drive.files().get_media(fileId=file["id"]).execute()
    local_path = "/tmp/" + file["name"]
    with open(local_path, "wb") as f:
        f.write(content)

    print("ダウンロード完了: " + file["name"])
    return local_path, file["id"]


def convert_to_jpeg(local_path):
    if not local_path.lower().endswith(".heic"):
        return local_path

    from PIL import Image
    import pillow_heif
    pillow_heif.register_heif_opener()

    jpeg_path = local_path.rsplit(".", 1)[0] + ".jpg"
    img = Image.open(local_path)
    img.save(jpeg_path, "JPEG")
    print("HEIC→JPEG変換完了: " + jpeg_path)
    return jpeg_path


def compress_for_x(image_path, max_bytes=5 * 1024 * 1024):
    if os.path.getsize(image_path) <= max_bytes:
        return image_path

    from PIL import Image
    img = Image.open(image_path)
    for quality in [85, 70, 55, 40]:
        img.save(image_path, "JPEG", quality=quality)
        if os.path.getsize(image_path) <= max_bytes:
            print("画像を圧縮しました (quality=" + str(quality) + ")")
            return image_path
    w, h = img.size
    img = img.resize((w // 2, h // 2))
    img.save(image_path, "JPEG", quality=85)
    print("画像をリサイズして圧縮しました")
    return image_path


def upload_to_folder(local_path, folder_id, creds):
    file_name = os.path.basename(local_path)
    ext = file_name.split(".")[-1].lower()
    mime_type = "image/png" if ext == "png" else "image/jpeg"

    token = creds.token
    metadata = json.dumps({"name": file_name, "parents": [folder_id]}).encode("utf-8")

    with open(local_path, "rb") as f:
        image_data = f.read()

    boundary = "boundary_abc123"
    body = (
        "--" + boundary + "\r\n"
        "Content-Type: application/json; charset=UTF-8\r\n\r\n"
        + metadata.decode("utf-8")
        + "\r\n--" + boundary + "\r\n"
        "Content-Type: " + mime_type + "\r\n\r\n"
    ).encode("utf-8") + image_data + ("\r\n--" + boundary + "--").encode("utf-8")

    res = requests.post(
        "https://www.googleapis.com/upload/drive/v3/files?uploadType=multipart",
        headers={
            "Authorization": "Bearer " + token,
            "Content-Type": "multipart/related; boundary=" + boundary,
        },
        data=body
    )
    print("Driveアップロード: " + str(res.status_code))
    res.raise_for_status()
    print("posted_xフォルダにアップロードしました")


def delete_if_both_posted(drive, file_id, local_path):
    file_name = os.path.basename(local_path)

    results = drive.files().list(
        q="'" + DRIVE_POSTED_THREADS_FOLDER_ID + "' in parents and name='" + file_name + "' and trashed=false",
        fields="files(id)"
    ).execute()

    if results.get("files"):
        drive.files().delete(fileId=file_id).execute()
        print("両方投稿済みのため元ファイルを削除しました")
    else:
        print("Threads側未投稿のため元ファイルは保持します")


def generate_caption(image_path):
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    ext = image_path.split(".")[-1].lower()
    mime_type = "image/png" if ext == "png" else "image/jpeg"

    with open(image_path, "rb") as f:
        image_data = f.read()

    for attempt in range(5):
        try:
            response = client.models.generate_content(
                model="gemini-2.5-flash-lite",
                contents=[types.Part.from_bytes(data=image_data, mime_type=mime_type), PROMPT]
            )
            return response.text.strip()
        except Exception as e:
            if attempt == 4:
                raise
            wait = 30 * (2 ** attempt)
            print(f"Gemini error (attempt {attempt + 1}/5), retrying in {wait}s: {e}")
            time.sleep(wait)


def upload_media(image_path):
    auth = OAuth1(X_API_KEY, X_API_SECRET, X_ACCESS_TOKEN, X_ACCESS_TOKEN_SECRET)
    ext = image_path.split(".")[-1].lower()
    mime_type = "image/png" if ext == "png" else "image/jpeg"

    with open(image_path, "rb") as f:
        image_data = f.read()

    init_res = requests.post(
        "https://upload.twitter.com/1.1/media/upload.json",
        auth=auth,
        data={"command": "INIT", "media_type": mime_type, "total_bytes": len(image_data), "media_category": "tweet_image"}
    )
    print("INIT: " + str(init_res.status_code), flush=True)
    print("INIT response: " + init_res.text, flush=True)
    init_res.raise_for_status()
    media_id = init_res.json()["media_id_string"]

    append_res = requests.post(
        "https://upload.twitter.com/1.1/media/upload.json",
        auth=auth,
        data={"command": "APPEND", "media_id": media_id, "segment_index": 0},
        files={"media": image_data}
    )
    print("APPEND: " + str(append_res.status_code))
    append_res.raise_for_status()

    finalize_res = requests.post(
        "https://upload.twitter.com/1.1/media/upload.json",
        auth=auth,
        data={"command": "FINALIZE", "media_id": media_id}
    )
    print("FINALIZE: " + str(finalize_res.status_code))
    finalize_res.raise_for_status()
    print("メディアアップロード完了: " + media_id)
    return media_id


def post_to_x(media_id, caption):
    auth = OAuth1(X_API_KEY, X_API_SECRET, X_ACCESS_TOKEN, X_ACCESS_TOKEN_SECRET)
    res = requests.post(
        "https://api.twitter.com/2/tweets",
        auth=auth,
        json={"text": caption, "media": {"media_ids": [media_id]}}
    )
    print("投稿レスポンス: " + str(res.status_code), flush=True)
    print("投稿レスポンス詳細: " + res.text, flush=True)
    res.raise_for_status()
    print("X投稿完了！ ID: " + res.json()["data"]["id"])


def update_log(file_name):
    log_path = "posted_log.json"
    with open(log_path) as f:
        log = json.load(f)
    log["posted"].append(file_name)
    log["history"].append({"file": file_name, "posted_at": datetime.utcnow().isoformat(), "platform": "x"})
    with open(log_path, "w") as f:
        json.dump(log, f, ensure_ascii=False, indent=2)
    print("ログ更新完了")


def main():
    creds = get_creds()
    drive = get_drive_client(creds)

    result = download_next_photo(drive)
    if not result:
        return

    local_path, file_id = result
    local_path = convert_to_jpeg(local_path)
    local_path = compress_for_x(local_path)
    file_name = os.path.basename(local_path)

    caption = generate_caption(local_path)
    print("生成された文章:\n" + caption)

    media_id = upload_media(local_path)
    post_to_x(media_id, caption)
    upload_to_folder(local_path, DRIVE_POSTED_X_FOLDER_ID, creds)
    delete_if_both_posted(drive, file_id, local_path)
    update_log(file_name)


if __name__ == "__main__":
    main()
