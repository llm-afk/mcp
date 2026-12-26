"""Build the F28035/XDS110 offline runtime from CCS and a prepared private Python."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import tempfile
from xml.etree import ElementTree
import zipfile

ROOT=Path(__file__).resolve().parents[1]

def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream,"sha256").hexdigest()

def target_files(source):
    database=source/"ccs_base/common/targetdb"
    queue=[database/p for p in ("devices/f28035.xml","connections/TIXDS110_Connection.xml",
        "drivers/tixds510c28x.xml","drivers/tixds510cla.xml")]
    selected=set()
    while queue:
        path=queue.pop().resolve(strict=True)
        if path in selected:continue
        if not path.is_relative_to(source):raise ValueError("TI XML reference escaped CCS")
        selected.add(path)
        if path.suffix.lower()!=".xml":continue
        for element in ElementTree.parse(path).iter():
            href=element.get("href") or (element.get("file") if element.tag=="driver" else None)
            if href:queue.append(path.parent/Path(href.replace("\\","/")))
    # Register IDs are selected by ISA, not explicit hrefs in device XML.
    selected.update(database.glob("drivers/TI_reg_ids/TMS320C28XX*"))
    selected.update(database.glob("drivers/TI_reg_ids/TMS192C2006*"))
    return selected

def pack(path,files):
    with zipfile.ZipFile(path,"w",compression=zipfile.ZIP_DEFLATED,compresslevel=6) as archive:
        for source,name in sorted(files,key=lambda item:item[1]):archive.write(source,name)

def record(path):
    return dict(path=path.name,bytes=path.stat().st_size,sha256=digest(path))

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ccs",type=Path,required=True)
    parser.add_argument("--python-runtime",type=Path,required=True)
    parser.add_argument("--vc-runtime",type=Path,default=Path(os.environ.get("SystemRoot","C:/Windows"))/"System32")
    args=parser.parse_args()
    source=args.ccs.resolve(strict=True)
    vendor=ROOT/"vendor"
    vendor.mkdir(exist_ok=True)
    selections=("ccs_base/DebugServer","ccs_base/common/bin","ccs_base/common/uscif",
        "ccs_base/emulation/windows/xds110_drivers","ccs_base/emulation/tpi","ccs_base/emulation/drivers")
    selected=target_files(source)
    for name in selections:selected.update(p for p in (source/name).rglob("*") if p.is_file())
    # DSS discovers core/driver metadata dynamically. Retain that small catalog;
    # only device and peripheral descriptions are limited to the F28035 closure.
    database=source/"ccs_base/common/targetdb"
    selected.update(p for p in database.rglob("*") if p.is_file() and
        p.relative_to(database).parts[0] not in ("Modules","devices"))
    for name in ("ccs_base/c2000/flashAlgorithms/FlashAPIInterface2803xV1_00.out",
                 "ccs_base/emulation/gel/f28035.gel"):
        selected.add(source/name)
    files=[(p,p.relative_to(source).as_posix()) for p in selected]
    files.extend((p,"jre/"+p.relative_to(source/"eclipse/jre").as_posix())
        for p in (source/"eclipse/jre").rglob("*") if p.is_file())
    files.append((source/"doc/Code_Composer_Studio_12.8.1_manifest.html",
        "notices/Code_Composer_Studio_12.8.1_manifest.html"))
    for name in ("msvcp140.dll","vcruntime140.dll","vcruntime140_1.dll","concrt140.dll"):
        if (args.vc_runtime/name).is_file() and not (source/"ccs_base/DebugServer/bin"/name).is_file():
            files.append((args.vc_runtime/name,"ccs_base/DebugServer/bin/"+name))
    pieces=[]
    with tempfile.TemporaryDirectory() as temporary:
        archive=Path(temporary)/"ti.zip"
        pack(archive,files)
        joined_hash=digest(archive)
        with archive.open("rb") as stream:
            number=1
            while data:=stream.read(32*1024*1024):
                path=vendor/f"ti-f28035.zip.part{number:03d}"
                path.write_bytes(data)
                pieces.append(record(path))
                number+=1
    python_root=args.python_runtime.resolve(strict=True)
    if not (python_root/"python.exe").is_file():raise ValueError("Prepared Python runtime is missing")
    python_files=[]
    for path in python_root.rglob("*"):
        relative=path.relative_to(python_root)
        if not path.is_file() or "__pycache__" in relative.parts or path.suffix==".pyc":continue
        if relative.parts[:2]==("Lib","site-packages") and (relative.parts[2]=="pip" or relative.parts[2].startswith("pip-")):continue
        python_files.append((path,relative.as_posix()))
    python_archive=vendor/"python-runtime.zip"
    pack(python_archive,python_files)
    manifest=dict(format=2,platform="windows-x64",targets=["F28035"],probes=["XDS110"],
        ti_source="CCS 12.8.1, emulation package 20.0.0.3178",python_source="Python 3.13.12; dependencies in requirements.lock",
        archive_sha256=joined_hash,parts=pieces,python=record(python_archive))
    (vendor/"manifest.json").write_text(json.dumps(manifest,indent=2)+"\n",encoding="utf-8")
    print(json.dumps(dict(ti_files=len(files),python_files=len(python_files),
        ti_MiB=round(sum(p["bytes"] for p in pieces)/1048576,2),python_MiB=round(python_archive.stat().st_size/1048576,2)),indent=2))

if __name__=="__main__":main()
