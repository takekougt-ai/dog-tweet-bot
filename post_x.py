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
視点（固定）：
•  語り手は飼い主でも犬でもない。写真に題名を付ける観察者として書く
•  飼い主の感想・予測は書かない。犬のセリフ・内心・意図も書かない
•  一人称（私、僕、ぼく）は使わない
書き方：
•  写真の説明や感想ではなく、写真に短い題名を付ける感覚で書く
•  少し詩的で、おしゃれでシュールな言い回しにする
•  写真の中で一番目を引く一点（姿勢、表情、毛の状態、構図）だけを言葉にする
•  声に出して読んで、自然な日本語になっている文だけを出す。主語と述語がきちんとつながっていること
良い例：
•  ふわふわ、宙を舞う
•  毛並みの芸術
•  眠りについた毛玉。
•  静かな午後、床に佇む
•  顔だけ浮いている謎の物体です
•  小さな命の、透明な檻。
悪い例（こういう文は書かない）：
•  首だけもふもふにする気満々ですね（日本語が不自然。犬の意図の決めつけ）
•  顔の毛、乾かすのに時間かかりそう（飼い主が知っているはずのことを推測している）
•  革ジャン似合いすぎなぽてぽて（「似合いすぎな＋名前」が不自然）
ルール：
•  絵文字は一切使わない
•  感嘆符（！）や過剰な句読点を避ける
•  口語の語尾「〜ですね」「〜そう」「〜だね」は使わない。感想や予測を書かない
•  飼い主が知っているはずのこと（毛が乾く時間、性格、好み、体調）を推測で書かない
•  犬が何を考えているか、何をする気かを決めつけない。見た目だけを書く
•  「かわいい」「癒される」などの陳腐な表現は使わない
•  本文は1行・8〜18文字程度。短いほどよい
•  犬の名前「ぽてぽて」は基本入れない
•  ハッシュタグは付けない
•  写真に写っていない事実（場所名、行事、他者の行動）を創作しない
•  文章のみ返答してください"""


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
