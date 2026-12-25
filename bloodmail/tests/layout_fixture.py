from email.message import EmailMessage
from pathlib import Path
import json,os,struct,zlib
home=Path(os.environ["HOME"])
def chunk(kind,data):
    return struct.pack(">I",len(data))+kind+data+struct.pack(">I",zlib.crc32(kind+data))
def png(w,h,colors):
    data=b"".join(b"\0"+b"".join(bytes(colors[(x//max(1,w//3))%len(colors)]) for x in range(w)) for _ in range(h))
    return b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR",struct.pack(">IIBBBBB",w,h,8,2,0,0,0))+chunk(b"IDAT",zlib.compress(data))+chunk(b"IEND",b"")
html='<div style="background-color:#dbeafe;padding:18px 24px;border-radius:16px"><h2 style="color:#172554">Studio digest</h2><p style="color:#1e3a8a">A field guide to the new collection.</p></div><table role="presentation" width="500" align="center" style="background-color:#fff7ed;padding:12px;border-radius:12px"><tr><td><img src="cid:one" width="200"><h3>Coastal study</h3><p>Blue and green tones.</p></td><td><img src="cid:two" width="200"><h3>Desert study</h3><p>Warm ochre tones.</p></td></tr></table><p>Approved <img src="cid:icon" width="20" height="20"> proof ready.</p><p><img src="https://example.test/unapproved" width="200"></p>'
mail=EmailMessage()
mail.set_content(html,subtype="html")
for cid,w,h,colors in [("one",200,96,[(65,105,180),(49,160,130),(140,190,220)]),("two",200,96,[(210,135,55),(233,183,95),(160,94,46)]),("icon",20,20,[(80,160,110)])]:
    mail.add_related(png(w,h,colors),maintype="image",subtype="png",cid="<"+cid+">",filename=cid+".png",disposition="inline")
path=home/"layout.eml"
path.write_bytes(mail.as_bytes())
m=json.loads(Path("tests/demo.json").read_text())["messages"][0]
m.update(account="Local",id="local:"+str(path),hasAttachments=True,html=html,body="Studio digest")
(home/"mail.json").write_text(json.dumps({"messages":[m]}))
