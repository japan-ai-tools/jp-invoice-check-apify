"""The Japanese side of every sentence that says why a PDF could not be read or checked."""
import re

SAY = [
    (r"(.+) are not accepted: that site.*", "このサイトの共有リンクは、自動の受け取りをサイトが断っているので使えません。ファイルを data:application/pdf;base64,... の形で送るか、直接のリンクを使ってください。"),
    (r"the base64 data is broken\.", "base64 のデータがこわれています。"),
    (r"the link's host name was not found.*", "リンクのサイト名が見つかりません。つづりを確かめてください。"),
    (r"the link points into a private network.*", "社内など、外から見えない場所へのリンクです。だれでも開けるリンクだけ読めます。"),
    (r"this is not a usable link\.", "リンクの形になっていません。"),
    (r"the link was sent on to an address.*", "リンクの先で、使えない住所へ送られました。"),
    (r"give a full link that starts.*", "https:// から始まるリンクを入れてください。リンクの中に利用者名やパスワードは入れられません。"),
    (r"only the usual web ports.*", "使えるポートは 80、443、8080、8443 だけです。"),
    (r"the site answered (\d+)\. It needs a login.*", r"サイトの返事は \1 でした。ログインが要るか、期限が切れています。"),
    (r"the site answered (\d+)\. Nothing is.*", r"サイトの返事は \1 でした。この場所にファイルがありません。"),
    (r"the site answered (\d+)\.", r"サイトの返事は \1 でした。"),
    (r"the file is over (\d+) MB\.", r"ファイルが \1 MB を超えています。"),
    (r"the download took over (\d+) seconds\.", r"受け取りに \1 秒より長くかかりました。"),
    (r"the site could not be reached.*", "サイトにつながりませんでした。"),
    (r"the link was sent on too many times\.", "リンクの転送が多すぎます。"),
    (r"PDF reading is not installed here.*", "ここではPDFを読めません。請求書を JSON で `invoices` に入れてください。"),
    (r"the link did not give a PDF file.*", "リンクの先がPDFではありません。ログインしていない画面で開き、ログインやプレビューの画面が出るなら、直接のリンクではありません。"),
    (r"the PDF has (\d+) pages\. At most (\d+).*", r"PDFが \1 ページあります。\2 ページまでで、1つのPDFに請求書は1枚です。"),
    (r"the PDF could not be opened.*", "PDFを開けませんでした。こわれているか、パスワードがかかっています。"),
    (r"the PDF holds a picture.*", "PDFの中身が文字ではなく絵です(スキャンか写真)。請求書ソフト、Excel、ブラウザで作ったPDFだけ読めます。"),
    (r"the PDF seems to hold more than one invoice.*", "1つのPDFに請求書が2枚以上あるようです。1枚ずつに分けてください。"),
    (r"reading the PDF took over (\d+) seconds\.", r"PDFを読むのに \1 秒より長くかかりました。"),
    (r"the PDF could not be read\.", "PDFを読めませんでした。"),
    (r"The run's time limit came too close.*", "実行の時間切れが近いので、このPDFは開いていません。新しい実行で送るか、時間の上限を長くしてください。"),
    (r"some lines show no tax rate.*", "税率の書いていない行を10%として読みました"),
    (r"no table of items was found", "品目の表が見つかりません"),
    (r"no grand total was found to compare with", "くらべるための合計が見つかりません"),
    (r"the lines that were read come to (-?\d+) yen with tax, but the page says (-?\d+) yen", r"読み取った行の合計は税込 \1 円ですが、PDFの合計は \2 円です"),
]


def ja(text):
    for pattern, out in SAY:
        m = re.fullmatch(pattern, str(text), re.S)
        if m:
            return m.expand(out)
    return str(text)
