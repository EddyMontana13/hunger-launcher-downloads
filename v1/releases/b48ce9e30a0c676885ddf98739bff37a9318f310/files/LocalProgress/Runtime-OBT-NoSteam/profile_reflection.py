"""Read reflected persistent values. Reject unsupported types instead of losing data."""
import struct


class Reflection:
    def __init__(self, reader):
        self.r = reader

    def fields(self, cls, inherited=False):
        result = []
        seen = set()
        while cls:
            f = self.r.q(cls + 0x50)
            while f:
                if f in seen or len(seen) > 2048:
                    raise ValueError('Invalid reflection chain')
                seen.add(f)
                result.append(dict(pointer=f, name=self.r.name(self.r.q(f+0x20)),
                    type=self.r.name(self.r.q(self.r.q(f+8))),
                    offset=self.r.d(f+0x44), size=self.r.d(f+0x34)))
                f = self.r.q(f+0x18)
            cls = self.r.q(cls+0x40) if inherited else 0
        return result

    def sparse(self, address, stride):
        rows = self.r.array(address, stride, 100000)
        bits_at = self.r.q(address+0x20) or address+0x10
        bits = int.from_bytes(self.r.read(bits_at, (len(rows)+7)//8), 'little') if rows else 0
        return [self.r.q(address)+i*stride for i in range(len(rows)) if bits & (1<<i)]

    def object_path(self, obj):
        parts=[]
        while obj:
            if len(parts)>32: raise ValueError('Invalid object path')
            parts.append(self.r.obj(obj)); obj=self.r.q(obj+0x20)
        return '.'.join(reversed(parts))

    def value(self, field, address, depth=0):
        if depth>12: raise ValueError('Reflection recursion limit')
        r=self.r; typ=r.name(r.q(r.q(field+8))); size=r.d(field+0x34)
        scalar={'IntProperty':'i','UInt32Property':'I','Int64Property':'q','UInt64Property':'Q',
                'FloatProperty':'f','DoubleProperty':'d','ByteProperty':'B','Int16Property':'h',
                'UInt16Property':'H','Int8Property':'b'}
        if typ in scalar: return struct.unpack('<'+scalar[typ], r.read(address,size))[0]
        if typ=='BoolProperty':
            # FBoolProperty bytes: FieldSize, ByteOffset, ByteMask, FieldMask.
            _,off,_,mask=r.read(field+0x70,4)
            return bool(r.read(address+off,1)[0]&mask)
        if typ=='NameProperty': return r.name(r.q(address))
        if typ=='EnumProperty': return self.value(r.q(field+0x70),address,depth+1)
        if typ=='StrProperty':
            raw=b''.join(r.array(address,2,65536))
            return raw.decode('utf-16-le').rstrip('\0')
        if typ=='StructProperty':
            cls=r.q(field+0x70)
            transient={'IDCounter','ArrayReplicationKey','DeltaFlags','ReplicationID',
                       'ReplicationKey','MostRecentArrayReplicationKey','OwnerSkinComponent'}
            return {f['name']:self.value(f['pointer'],address+f['offset'],depth+1)
                    for f in self.fields(cls,True) if f['name'] not in transient}
        if typ=='ArrayProperty':
            inner=r.q(field+0x78); stride=r.d(inner+0x34)
            rows=r.array(address,stride,16384); ptr=r.q(address)
            return [self.value(inner,ptr+i*stride,depth+1) for i in range(len(rows))]
        if typ in ('ObjectProperty','ClassProperty'):
            return self.object_path(r.q(address)) if r.q(address) else None
        if typ=='MapProperty':
            key=r.q(field+0x70); val=r.q(field+0x78)
            # FScriptMapLayout.ValueOffset and FScriptSetLayout hash offsets/size/alignment.
            valoff,nexthash,hashindex,stride=struct.unpack('<iiii',r.read(field+0x80,16)); elemoff=0
            if not (0<=elemoff<stride<=4096 and 0<=valoff<stride):
                raise ValueError(f'Unknown map layout {r.read(field+0x70,64).hex()}')
            return [{'key':self.value(key,p+elemoff,depth+1),'value':self.value(val,p+elemoff+valoff,depth+1)}
                    for p in self.sparse(address,stride)]
        raise ValueError(f'Unsupported persistent field {r.name(r.q(field+0x20))}: {typ}')

    def selected(self,obj,names):
        fields={f['name']:f for f in self.fields(self.r.q(obj+0x10),True)}
        return {name:self.value(fields[name]['pointer'],obj+fields[name]['offset']) for name in names}
