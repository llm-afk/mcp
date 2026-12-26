"""One persistent TI DSS subprocess. A timeout invalidates this connection."""
from collections import deque
from contextlib import suppress
import json
import os
from pathlib import Path
import queue
import subprocess
import threading

class DebugError(RuntimeError):
    def __init__(self, code, message, *, completion_unknown=False):
        super().__init__(message)
        self.code, self.completion_unknown = code, completion_unknown

def runtime(root=None):
    base = Path(root or os.environ.get("XDS110_MCP_RUNTIME") or os.environ.get("TI_MCP_RUNTIME") or Path(__file__).resolve().parents[1]/".runtime/ti")
    roots = [base]
    if not (root or os.environ.get("XDS110_MCP_RUNTIME") or os.environ.get("TI_MCP_RUNTIME")):
        for drive in ("C:/ti", "D:/ti"):
            for pattern in ("uniflash_*", "ccs*"):
                roots.extend(sorted(Path(drive).glob(pattern), reverse=True))
    for folder in roots:
        for candidate in (folder, folder/"ccs", folder/"deskdb/content/TICloudAgent/win"):
            if (candidate/"ccs_base/DebugServer/packages/ti/dss/java/dss.jar").is_file():
                return candidate.resolve()
    raise DebugError("RUNTIME_MISSING","Run setup.cmd or set XDS110_MCP_RUNTIME to a CCS/DSS runtime")

def native_path(path):
    """Reject unsupported paths before the old TI XPCOM engine can abort."""
    path=Path(path).absolute()
    if not str(path).isascii():
        raise DebugError("NATIVE_PATH","TI native components require ASCII paths. Clone and build in an English directory such as C:/work/xds110-mcp; spaces are supported.")
    return path

def java_path(root):
    paths = [root/"jre/bin/java.exe", root/"eclipse/jre/bin/java.exe"]
    if tuple(p.lower() for p in root.parts[-4:]) == ("deskdb", "content", "ticloudagent", "win"):
        paths.append(root.parents[3]/"jre/bin/java.exe")
    paths.append(Path(__file__).resolve().parents[1]/".runtime/ti/jre/bin/java.exe")
    for p in paths:
        if p.is_file():
            return p
    raise DebugError("JAVA_MISSING", "Install Java bundled with TI CCS or UniFlash")


class Backend:
    def __init__(self, root=None):
        self.root = native_path(runtime(root))
        java = java_path(self.root)
        base = self.root/"ccs_base"
        env = os.environ.copy()
        env["PATH"] = os.pathsep.join((str(base/"DebugServer/bin"),str(base/"common/bin"),env.get("PATH","")))
        self.logs = deque(maxlen=80)
        self.responses = queue.Queue()
        self.sequence = 0
        self.lock = threading.Lock()
        self.process = subprocess.Popen([
            str(java),"-Xmx384m","-Dfile.encoding=UTF-8","--add-opens=java.base/java.util=ALL-UNNAMED",
            "-cp",str(base/"DebugServer/packages/ti/dss/java/*"),
            "org.mozilla.javascript.tools.shell.Main",str(native_path(Path(__file__).with_name("bridge.js"))),
        ],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=env,
            creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        threading.Thread(target=self._read,daemon=True).start()
        threading.Thread(target=self._errors,daemon=True).start()

    def _read(self):
        try:
            for raw in self.process.stdout:
                line = raw.decode("utf-8",errors="replace").rstrip()
                if line.startswith("TIMCP "):
                    self.responses.put(json.loads(line[6:]))
                else:
                    self.logs.append(line)
        except Exception as err:
            self.logs.append(str(err))
        finally:
            self.responses.put(None)

    def _errors(self):
        try:
            for raw in self.process.stderr:
                self.logs.append(raw.decode("utf-8",errors="replace").rstrip())
        except (OSError,ValueError):
            pass

    def call(self, operation, timeout=20, **params):
        with self.lock:
            if self.process.poll() is not None:
                raise DebugError("BACKEND_EXITED","TI DSS exited. Open a new session.")
            self.sequence += 1
            for name in (("ccxml","symbols") if operation=="open" else ("path",) if operation=="program" else ()):
                if params.get(name):
                    params[name]=str(native_path(params[name]))
            payload = dict(id=self.sequence,op=operation,**params)
            try:
                self.process.stdin.write((json.dumps(payload,ensure_ascii=True)+"\n").encode("ascii"))
                self.process.stdin.flush()
                result = self.responses.get(timeout=timeout)
                if not result or result.get("id") != self.sequence:
                    raise DebugError("BACKEND_EXITED","DSS response lost. "+"\n".join(self.logs),completion_unknown=True)
            except queue.Empty as err:
                with suppress(Exception):
                    self.close()
                raise DebugError("BACKEND_TIMEOUT","TI operation timed out. Target completion is unknown. Reconnect to inspect.",completion_unknown=True) from err
            except (BrokenPipeError,OSError) as err:
                with suppress(Exception):
                    self.close()
                raise DebugError("BACKEND_EXITED",str(err),completion_unknown=True) from err
            if not result.get("ok"):
                uncertain=operation in {"program","write_memory","write_register","reset","flash_boot","resume","step",
                                       "halt","breakpoint_set","breakpoint_remove"}
                detail=result.get("error","Unknown TI error")
                if self.logs:
                    detail+="\nTI diagnostics:\n"+"\n".join(self.logs)
                raise DebugError(result.get("code") or "TI_ERROR",detail,completion_unknown=uncertain)
            return result.get("data",{})

    def close(self):
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait(timeout=5)
        for stream in (self.process.stdin,self.process.stdout,self.process.stderr):
            if stream:
                stream.close()
