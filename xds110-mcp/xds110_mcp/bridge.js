/* Persistent JSON-lines bridge to the documented TI DSS API (Rhino / Java 11). */
importPackage(Packages.com.ti.ccstudio.scripting.environment);
// CCS 12.8 ships an older Rhino without the JavaScript JSON global. Reuse TI's
// bundled org.json parser; never evaluate input as JavaScript.
function fromJava(value) {
    if(value===null || Packages.org.json.JSONObject.NULL.equals(value))return null;
    if(typeof value==="boolean" || typeof value==="number" || typeof value==="string")return value;
    if(value instanceof Packages.org.json.JSONObject) {
        var output={},keys=value.keys();
        while(keys.hasNext()){var name=String(keys.next());output[name]=fromJava(value.get(name));}
        return output;
    }
    if(value instanceof Packages.org.json.JSONArray) {
        var array=[];for(var i=0;i<value.length();++i)array.push(fromJava(value.get(i)));return array;
    }
    if(value instanceof java.lang.Boolean)return value.booleanValue();
    if(value instanceof java.lang.Number)return Number(value);
    return String(value);
}
function toJava(value) {
    if(value===null || typeof value==="undefined")return Packages.org.json.JSONObject.NULL;
    if(typeof value==="boolean")return new java.lang.Boolean(value);
    if(typeof value==="number")return new java.lang.Double(value);
    if(typeof value==="string")return new java.lang.String(value);
    if(value instanceof java.lang.Object && value.getClass().isArray())
        return new Packages.org.json.JSONArray(value);
    if(Object.prototype.toString.call(value)==="[object Array]") {
        var array=new Packages.org.json.JSONArray();
        for(var i=0;i<value.length;++i)array["put(java.lang.Object)"](toJava(value[i]));
        return array;
    }
    var object=new Packages.org.json.JSONObject();
    for(var key in value)if(value.hasOwnProperty(key))
        object["put(java.lang.String,java.lang.Object)"](String(key),toJava(value[key]));
    return object;
}
var JSON={
    parse:function(text){return fromJava(new Packages.org.json.JSONObject(text));},
    stringify:function(value){return String(toJava(value).toString());}
};
function contains(array,value) {
    for(var i=0;i<array.length;++i)if(array[i]===value)return true;
    return false;
}
var environment = ScriptingEnvironment.instance(), server = null, session = null;
var owned = {}, symbols = null;
var reader = new java.io.BufferedReader(new java.io.InputStreamReader(java.lang.System["in"],"UTF-8"));
function emit(value) { java.lang.System.out.println("TIMCP " + JSON.stringify(value)); }
function flag(name,value) {
    session.options.setBoolean(name,value);
    if (session.options.getBoolean(name) !== value) throw Error("Option readback failed: " + name);
}
function halted() { if (!session.target.isHalted()) throw Error("Explicit halt required"); }
function targetState() { return {connected:session.target.isConnected(),halted:session.target.isHalted()}; }
function getMemory(page,address,count,unitBits,singleWords) {
    if(singleWords && count>1) {
        var words=[];
        for(var i=0;i<count;i++)words.push(Number(session.memory.readData(page,address+i,unitBits,false)));
        return words;
    }
    if(count<=4096) {
        var single=session.memory.readData(page,address,unitBits,count,false);
        if(single.length!==count)throw Error("Short memory read");
        return single;
    }
    var output=java.lang.reflect.Array.newInstance(java.lang.Long.TYPE,count);
    for (var offset=0; offset<count; offset+=4096) {
        var size=Math.min(4096,count-offset);
        var values=session.memory.readData(page,address+offset,unitBits,size,false);
        if (values.length!==size) throw Error("Short memory read");
        java.lang.System.arraycopy(values,0,output,offset,size);
    }
    return output;
}
function closeSession() {
    var errors=[];
    if(session) {
        for(var id in owned) {
            try {session.breakpoint.remove(Number(id)); delete owned[id];} catch(e) {errors.push(String(e));}
        }
        try {if(session.target.isConnected())session.target.disconnect();} catch(e) {errors.push(String(e));}
        try {session.terminate();} catch(e) {errors.push(String(e));}
    }
    session=null; symbols=null;
    if(server) {try {server.stop();} catch(e) {errors.push(String(e));}}
    server=null;
    if(errors.length) throw Error("Close incomplete: "+errors.join("; "));
    return {closed:true};
}
function openSession(request) {
    if(session) throw Error("Already connected");
    server=environment.getServer("DebugServer.1");
    server.setConfig(request.ccxml);
    var cores=server.getListOfCPUs(), selected=null, names=[];
    if(!cores || !cores.length)throw Error("No configured CPU. Check CCXML values and installed target support.");
    for(var i=0;i<cores.length;++i) {
        var name=String(cores[i]); names.push(name);
        if(name===request.core || name.slice(-(request.core.length+1))==="/"+request.core) {
            if(selected)throw Error("Ambiguous core"); selected=name;
        }
    }
    if(!selected) throw Error("Core unavailable: "+request.core+", candidates: "+names.join(", "));
    session=server.openSession(selected);
    if(session.target.isConnected())throw Error("Unexpected automatic connect");
    flag("ConnectOnStartup",false); flag("HaltOnConnect",false); flag("AutoResetOnConnect",false);
    flag("AutoRunToLabelOnRestart",false); flag("AutoRunToLabelOnReset",false);
    flag("EnableInstalledBreakpoint",false); flag("UseLegacyStopMode",false);
    flag("AllowInterruptsWhenHalted",request.connection==="polite");
    if(request.connection==="polite")flag("PoliteRealtimeMode",true);
    session.target.connect();
    if(request.symbols) {
        symbols=request.symbols;
        session.symbol.load(symbols);
    }
    return {core:selected,cores:names,state:targetState()};
}
function check(request) {
    var values=[];
    for(var i=0;i<request.checks.length;++i) {
        var c=request.checks[i];
        var value=Number(session.memory.readData(c.page,c.address,request.unit_bits,false));
        values.push({name:c.name,value:value});
        if((value & c.mask)!==c.expected)throw Error("Target check failed: "+c.name+" ("+value+")");
    }
    return values;
}
function command(q) {
    if(q.op==="open")return openSession(q);
    if(q.op==="close")return closeSession();
    if(!session || !session.target.isConnected())throw Error("No connected target");
    if(q.op==="status")return targetState();
    if(q.op==="read_batch") {
        if(q.consistency==="halted")halted();
        var result=[];
        for(var i=0;i<q.items.length;++i) {
            var item=q.items[i],value;
            if(item.kind==="memory")
                value={values:getMemory(item.page,item.address,item.count,q.unit_bits,item.single_words)};
            else if(item.kind==="register") {
                halted();value={value:String(session.memory.readRegister(item.name,false))};
            } else value={value:String(session.expression.evaluateToString(item.name))};
            result.push(value);
        }
        if(q.consistency==="halted")halted();
        return {items:result};
    }
    if(q.op==="checks")return check(q);
    if(q.op==="memory")return {values:getMemory(q.page,q.address,q.count,q.unit_bits,q.single_words)};
    if(q.op==="register") {halted();return {value:String(session.memory.readRegister(q.name,false))};}
    if(q.op==="symbol") {
        try {return {address:String(session.expression.evaluate("&("+q.name+")")),source:"C expression"};}
        catch(e) {return {address:String(session.symbol.getAddress(q.name)),source:"linker symbol"};}
    }
    if(q.op==="write_memory") {
        halted();
        var values=java.lang.reflect.Array.newInstance(java.lang.Long.TYPE,q.values.length);
        for(var i=0;i<q.values.length;++i)values[i]=q.values[i];
        session.memory["writeData(int,long,long[],int)"](q.page,q.address,values,q.unit_bits);
        return {written:true};
    }
    if(q.op==="write_register") {
        halted(); session.memory.writeRegister(q.name,q.value);return {written:true};
    }
    if(q.op==="halt") {session.target.halt();halted();return targetState();}
    if(q.op==="resume") {halted();session.target.runAsynch();return targetState();}
    if(q.op==="reset") {halted();session.target.reset();return targetState();}
    if(q.op==="step") {halted();session.target.asmStep.into();return {state:targetState(),pc:String(session.memory.readRegister("PC",false))};}
    if(q.op==="wait") {
        var end=java.lang.System.currentTimeMillis()+q.timeout_ms;
        while(!session.target.isHalted()&&java.lang.System.currentTimeMillis()<end)java.lang.Thread.sleep(10);
        return targetState();
    }
    if(q.op==="breakpoint_types") {
        var types=session.breakpoint.getTypes(), names=[];
        for(var i=0;i<types.length;++i)names.push({id:i,name:String(types[i])});
        return {types:names};
    }
    if(q.op==="breakpoint_set") {
        halted();
        // TI documents 0 as automatic (may patch code), 1 as hardware on C28x.
        var types=session.breakpoint.getTypes();
        if(types.length<2 || !String(types[1]).match(/hardware/i))throw Error("Hardware breakpoint type 1 unavailable on this target");
        var properties=session.breakpoint.createProperties(1);
        var locations=["Hardware Configuration.Location","Hardware Configuration.Type.Location",
            "Hardware Configuration.Type.Location Type.Location"];
        var selected=false;
        for(var i=0;i<locations.length;++i) {
            try {properties.setString(locations[i],"0x"+q.address.toString(16));selected=true;break;}
            catch(e) {}
        }
        if(!selected)throw Error("No supported hardware execution breakpoint location property");
        var id=session.breakpoint.add(properties);
        if(id<0)throw Error("No hardware breakpoint available");
        owned[String(id)]={id:Number(id),address:q.address};
        return owned[String(id)];
    }
    if(q.op==="breakpoint_remove") {
        halted();
        if(!owned[String(q.breakpoint_id)])throw Error("Breakpoint not owned by this session");
        session.breakpoint.remove(q.breakpoint_id);delete owned[String(q.breakpoint_id)];return {removed:true};
    }
    if(q.op==="breakpoint_list") {
        var list=[];for(var id in owned)list.push(owned[id]);return {breakpoints:list};
    }
    if(q.op==="verify_symbols") {
        halted();
        if(!symbols)throw Error("Profile has no symbols");
        session.memory.verifyProgram(symbols);return {symbols_verified:true};
    }
    if(q.op==="program") {
        halted();
        if(!q.sectors.length)throw Error("Select explicit erase sectors");
        session.flash.options.setString("FlashOperations","Erase, Program, Verify");
        if(String(session.flash.options.getString("FlashOperations"))!=="Erase, Program, Verify")throw Error("Flash mode readback mismatch");
        var available=[];
        for(var i=65;i<=90;++i){
            var name="FlashSector"+String.fromCharCode(i);
            if(session.flash.options.optionExist(name))available.push(name);
        }
        if(!available.length)throw Error("This target needs a different Flash sector option adapter");
        for(var i=0;i<q.sectors.length;++i)if(!contains(available,q.sectors[i]))throw Error("Unknown Flash sector option");
        for(var i=0;i<available.length;++i) {
            var name=available[i],enabled=contains(q.sectors,name);
            session.flash.options.setBoolean(name,enabled);
            if(session.flash.options.getBoolean(name)!==enabled)throw Error("Sector selection mismatch");
        }
        environment.setScriptTimeout(90000);
        try {
            session.memory.loadBinaryProgram(q.path,q.address);
            session.memory.verifyBinaryProgram(q.path,q.address);
        } finally {environment.setScriptTimeout(15000);}
        return {programmed:true,ti_verified:true,state:targetState()};
    }
    if(q.op==="flash_boot") {
        halted();
        for(var i=0;i<q.words.length;++i) {
            var w=q.words[i];
            session.memory["writeData(int,long,long,int)"](w.page,w.address,w.expected,q.unit_bits);
        }
        check({checks:q.words,unit_bits:q.unit_bits});
        session.target.reset();
        if(q.run)session.target.runAsynch();
        return targetState();
    }
    throw Error("Unknown operation "+q.op);
}
environment.setScriptTimeout(15000);
var line;
while((line=reader.readLine())!==null) {
    var q=null;
    try {
        q=JSON.parse(String(line));
        var result=command(q);
        emit({id:q.id,ok:true,data:result});
    }catch(e) {
        var code="TI_ERROR";
        if(q && q.op!=="open" && q.op!=="close") {
            try {if(!session || !session.target.isConnected())code="TARGET_DISCONNECTED";}
            catch(stateError) {code="TARGET_DISCONNECTED";}
        }
        emit({id:q?q.id:null,ok:false,code:code,error:String(e)});
    }
}
try {closeSession();}catch(e) {}
