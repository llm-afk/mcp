"""USB driver status through Windows Configuration Manager; no PowerShell module dependency."""
import ctypes as c
import json
import os

def driver_status():
    if os.name!="nt":
        return {"supported":False,"devices":[],"needs_install":False}
    dll=c.WinDLL("cfgmgr32.dll")
    size=c.c_ulong()
    flags=0x101 # CM_GETIDLIST_FILTER_ENUMERATOR (1) | CM_GETIDLIST_FILTER_PRESENT (0x100)
    dll.CM_Get_Device_ID_List_SizeW.argtypes=[c.POINTER(c.c_ulong),c.c_wchar_p,c.c_ulong]
    dll.CM_Get_Device_ID_ListW.argtypes=[c.c_wchar_p,c.c_wchar_p,c.c_ulong,c.c_ulong]
    dll.CM_Locate_DevNodeW.argtypes=[c.POINTER(c.c_ulong),c.c_wchar_p,c.c_ulong]
    dll.CM_Get_DevNode_Status.argtypes=[c.POINTER(c.c_ulong),c.POINTER(c.c_ulong),c.c_ulong,c.c_ulong]
    if dll.CM_Get_Device_ID_List_SizeW(c.byref(size),"USB",flags)!=0:
        raise OSError("Cannot enumerate Windows USB device identifiers")
    buffer=c.create_unicode_buffer(size.value)
    if dll.CM_Get_Device_ID_ListW("USB",buffer,size.value,flags)!=0:
        raise OSError("USB device inventory changed; run setup again")
    devices=[]
    for identifier in buffer[:size.value].split("\0"):
        if not identifier.upper().startswith("USB\\VID_0451&PID_BEF3"):
            continue
        node,status,problem=c.c_ulong(),c.c_ulong(),c.c_ulong()
        if dll.CM_Locate_DevNodeW(c.byref(node),identifier,0)!=0:
            continue
        result=dll.CM_Get_DevNode_Status(c.byref(status),c.byref(problem),node,0)
        if result:
            raise OSError(f"Cannot query driver status for {identifier}: {result}")
        devices.append(dict(instance_id=identifier,problem=problem.value))
    return dict(supported=True,devices=devices,needs_install=any(d["problem"] for d in devices))

if __name__=="__main__":
    result=driver_status()
    print(json.dumps(result,indent=2))
    raise SystemExit(42 if result["needs_install"] else 0)
