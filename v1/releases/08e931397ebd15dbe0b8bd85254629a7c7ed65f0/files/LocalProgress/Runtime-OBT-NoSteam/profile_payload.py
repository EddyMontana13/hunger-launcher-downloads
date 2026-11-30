"""Build borrowed native inputs from a validated semantic profile for one process."""
import struct
from profile_reflection import Reflection

def quest_count(value):
    if type(value) not in (int,float) or not 0 <= value <= 0xffffffff or int(value)!=value:
        raise ValueError('Quest count cannot be migrated to OBT uint32')
    return int(value)

class Names:
    def __init__(self,r):
        self.by_text={}
        pool=r.base+0xa40afc0
        current,cursor=struct.unpack('<II',r.read(pool+8,8))
        if current>8191 or cursor>131072: raise ValueError('Invalid name pool')
        key=(r.base,current,cursor,r.q(pool+0x10+8*current))
        cached=getattr(r,'_payload_names_cache',None)
        if cached is not None and cached[0]==key:
            self.by_text=cached[1]
            return
        first_block=0;first_offset=0
        # FName entries are append-only. Pool growth must not rescan every old
        # name while the reward transaction has the game paused.
        if cached is not None:
            old=cached[0]
            if (old[0]==r.base and old[1]<=current
                    and (old[1]<current or old[2]<=cursor)
                    and r.q(pool+0x10+8*old[1])==old[3]):
                self.by_text=dict(cached[1])
                first_block,first_offset=old[1],old[2]
        for block in range(first_block,current+1):
            start=first_offset if block==first_block else 0
            end_offset=cursor if block==current else 131072
            data=r.read(r.q(pool+0x10+8*block)+start,end_offset-start)
            off=0
            while off+2<=len(data):
                header=struct.unpack_from('<H',data,off)[0]; length=header>>6
                if not length: break
                end=off+2+length*(2 if header&1 else 1)
                if end>len(data): raise ValueError('Invalid name entry')
                text=data[off+2:end].decode('utf-16-le' if header&1 else 'ascii')
                self.by_text.setdefault(text.casefold(),(block<<16)|((start+off)//2))
                off=(end+1)&~1
        # Reader lifetime scopes this to one process. Invalidate on pool growth
        # or relocation; never reuse UObject pointers or mutable gameplay data.
        if r.read(pool+8,8)==struct.pack('<II',current,cursor):
            r._payload_names_cache=(key,self.by_text)
    def get(self,text):
        try:return self.by_text[text.casefold()]
        except KeyError:
            stem,_,suffix=text.rpartition('_')
            if suffix.isdecimal() and stem.casefold() in self.by_text and int(suffix)<0xffffffff:
                return self.by_text[stem.casefold()]|((int(suffix)+1)<<32)
            raise ValueError('Saved name not loaded by this game build: '+text)

class Payload:
    def __init__(self,base,r):
        self.base=base; self.data=bytearray(); self.r=r;self.names=Names(r);self.ref=Reflection(r)
    def reserve(self,size):
        self.data.extend(b'\0'*(-len(self.data)%16));off=len(self.data);self.data.extend(b'\0'*size)
        return off
    def add(self,raw):
        off=self.reserve(len(raw));self.data[off:off+len(raw)]=raw;return self.base+off
    def pack(self,fmt,off,*values):struct.pack_into('<'+fmt,self.data,off,*values)
    def quests(self,rows):
        header=self.reserve(16);at=self.reserve(len(rows)*48)
        self.pack('Qii',header,self.base+at if rows else 0,len(rows),len(rows))
        for i,row in enumerate(rows):
            xp=row['characterExperience']
            if type(xp) not in (int,float) or not 0<=xp<=0xffffffff or int(xp)!=xp:
                raise ValueError('Quest starting experience must be uint32')
            dst=at+i*48; self.pack('QIBB',dst,self.names.get(row['quest']),int(xp),row['status'],row['questType'])
            if row['expiresAt'] is not None:self.pack('qB',dst+16,row['expiresAt'],1)
            obj=row['objectives'];p=self.reserve(24*len(obj))
            self.pack('Qii',dst+32,self.base+p if obj else 0,len(obj),len(obj))
            for j,value in enumerate(obj):
                self.pack('QB3xIIi',p+j*24,self.names.get(value['objective']),value['status'],
                          quest_count(value['currentProgression']),quest_count(value['target']),value['stageIndex'])
        return self.base+header
    def value(self,field,value,off):
        r=self.r;typ=r.name(r.q(r.q(field+8)));size=r.d(field+0x34)
        scalar={'IntProperty':'i','UInt32Property':'I','Int64Property':'q','UInt64Property':'Q',
                'FloatProperty':'f','DoubleProperty':'d','ByteProperty':'B','Int16Property':'h',
                'UInt16Property':'H','Int8Property':'b'}
        if typ in scalar:self.pack(scalar[typ],off,value)
        elif typ=='NameProperty':self.pack('Q',off,self.names.get(value))
        elif typ=='EnumProperty':self.value(r.q(field+0x70),value,off)
        elif typ=='BoolProperty':
            _,byteoff,_,mask=r.read(field+0x70,4)
            self.data[off+byteoff]=(self.data[off+byteoff]&~mask)|(mask if value else 0)
        elif typ=='StrProperty':
            raw=(value+'\0').encode('utf-16-le');p=self.add(raw)
            self.pack('Qii',off,p,len(raw)//2,len(raw)//2)
        elif typ=='StructProperty':
            fields=self.ref.fields(r.q(field+0x70),True)
            for f in fields:
                if f['name'] in value:self.value(f['pointer'],value[f['name']],off+f['offset'])
                elif f['name'] in ('ReplicationID','ReplicationKey','MostRecentArrayReplicationKey'):
                    self.pack('i',off+f['offset'],-1)
            if set(value)-{f['name'] for f in fields}:raise ValueError('Unknown struct fields')
        elif typ=='ArrayProperty':
            inner=r.q(field+0x78);stride=r.d(inner+0x34);at=self.reserve(stride*len(value))
            self.pack('Qii',off,self.base+at if value else 0,len(value),len(value))
            for i,item in enumerate(value):self.value(inner,item,at+i*stride)
        elif typ=='MapProperty':
            # Borrowed sparse input for FMapProperty::CopyValuesInternal, which
            # allocates destination elements and rebuilds its own hash table.
            if size!=80 or r.read(field+0x98,1)!=b'\0' or len(value)>128:
                raise ValueError('Unsupported map storage layout')
            key=r.q(field+0x70);val=r.q(field+0x78)
            valoff,_,_,stride=struct.unpack('<4i',r.read(field+0x80,16))
            if not 0<=valoff<stride<=4096:raise ValueError('Invalid map element layout')
            at=self.reserve(stride*len(value))
            self.pack('Qii',off,self.base+at if value else 0,len(value),len(value))
            self.data[off+0x10:off+0x20]=((1<<len(value))-1).to_bytes(16,'little')
            self.pack('IIii',off+0x28,len(value),128,-1,0)
            for i,row in enumerate(value):
                self.value(key,row['key'],at+i*stride)
                self.value(val,row['value'],at+i*stride+valoff)
        else:raise ValueError('No restore encoder for '+typ)
    def property(self,field,value):
        off=self.reserve(self.r.d(field+0x34));self.value(field,value,off);return self.base+off

def script_structs(r,names,requested):
    wanted={names.get(name):name for name in requested};result={}
    objects=r.q(r.base+0xa4ee730); count=r.d(r.base+0xa4ee744)
    if count>2000000:raise ValueError('Unexpected UObject count')
    for first in range(0,count,65536):
        chunk=r.q(objects+8*(first//65536));n=min(65536,count-first)
        data=r.read(chunk,n*24)
        for i in range(n):
            obj,flags=struct.unpack_from('<QI',data,i*24)
            if not obj or flags&0x10200000:continue
            tag=r.q(obj+0x18)
            if tag in wanted and r.obj(r.q(obj+16))=='ScriptStruct':
                result[wanted[tag]]=obj
                if len(result)==len(wanted):return result
    raise ValueError('Required state structures are not loaded: '+str(set(requested)-set(result)))
