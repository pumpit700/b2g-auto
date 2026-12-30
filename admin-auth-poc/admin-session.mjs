// One SQLite-backed Durable Object per approved Google subject. No public enrollment.
const HOUR=3600000, IDLE_MS=2*HOUR, MAX_MS=12*HOUR, TRUST_MS=30*24*HOUR;
const decode=value=>Uint8Array.from(atob(value),c=>c.charCodeAt(0));
const importPublic=value=>crypto.subtle.importKey("raw",decode(value),
  {name:"ECDSA",namedCurve:"P-256"},false,["verify"]);
const encoder = new TextEncoder();
const alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567";

function decodeKey(value) {
  if (typeof value !== "string" || !/^[A-Z2-7]{32}$/.test(value)) throw Error("mfa_unavailable");
  let buffer = 0, bits = 0;
  const bytes = [];
  for (const char of value) {
    buffer = (buffer << 5) | alphabet.indexOf(char);
    bits += 5;
    if (bits >= 8) {
      bits -= 8;
      bytes.push((buffer >>> bits) & 255);
    }
  }
  return new Uint8Array(bytes);
}

// RFC 6238 Google Authenticator defaults. Reject each accepted time step on reuse.
async function matchCode(secret, code, now, lastStep) {
  const key = await crypto.subtle.importKey("raw", decodeKey(secret),
    {name:"HMAC", hash:"SHA-1"}, false, ["sign"]);
  const current = Math.floor(now / 30000);
  let matched = -1;
  for (const step of [current - 1, current, current + 1]) {
    const counter = new DataView(new ArrayBuffer(8));
    counter.setBigUint64(0, BigInt(step));
    const mac = new DataView(await crypto.subtle.sign("HMAC", key, counter));
    const value = (mac.getUint32(mac.getUint8(19) & 15) & 0x7fffffff) % 1000000;
    if (value === Number(code) && step > lastStep) matched = step;
  }
  return matched;
}

export async function digest(value) {
  const hash = await crypto.subtle.digest("SHA-256", encoder.encode(value));
  return btoa(String.fromCharCode(...new Uint8Array(hash)));
}

export class AdminSession {
  constructor(ctx, env) {
    this.ctx = ctx;
    this.env = env;
  }

  async fetch(request) {
    const input = await request.json();
    // Serialize verification, rate limits, rotation and revocation across all tabs and locations.
    return this.ctx.blockConcurrencyWhile(async () => {
      const now = Date.now();
      const data = await this.ctx.storage.get("auth") || {};
      const deny = (error, status = 401) => Response.json({error}, {status});
      const save = () => this.ctx.storage.put("auth", data);
      const {action,origin,binding,session,code,device,publicKey,proof}=input;
      data.devices=(data.devices||[]).filter(d=>d.expires>now);
      data.sessions=(data.sessions||[]).filter(s=>s.until>now && s.expires>now);
      const known=data.devices.find(d=>d.id===device && d.origin===origin);
      if (action==="identity") {
        if (!known) return Response.json({ok:true});
        known.challenge=crypto.randomUUID();
        known.binding=binding;
        known.deadline=now+180000;
        await save();
        return Response.json({ok:true,challenge:known.challenge});
      }
      if (action==="verify") {
        let trusted;
        if (proof!==undefined) {
          if (!known?.challenge || known.deadline<=now || known.binding!==binding ||
              typeof proof!=="string" || !/^[A-Za-z0-9+/]{86}==$/.test(proof))
            return deny("device_expired");
          const valid=await crypto.subtle.verify({name:"ECDSA",hash:"SHA-256"},
            await importPublic(known.key),decode(proof),encoder.encode(known.challenge));
          if (!valid) return deny("device_expired");
          delete known.challenge;
          trusted=known;
        } else {
          if (now<data.lockedUntil) return deny("too_many_attempts",429);
          if (typeof code!=="string" || !/^\d{6}$/.test(code)) return deny("invalid_code");
          if (publicKey!==undefined) {
            if (typeof publicKey!=="string" || publicKey.length!==88) return deny("invalid_device",400);
            try { await importPublic(publicKey); } catch { return deny("invalid_device",400); }
          }
          const step=await matchCode(this.env.ADMIN_TOTP_SECRET,code,now,data.lastStep??-1);
          if (step<0) {
            if (!(now<data.windowEnd)) {data.windowEnd=now+300000;data.failures=0;}
            if (++data.failures>=5) data.lockedUntil=now+300000;
            await save();
            return data.failures>=5?deny("too_many_attempts",429):deny("invalid_code");
          }
          data.lastStep=step; data.failures=0;
          if (publicKey) {
            trusted={id:crypto.randomUUID(),origin,key:publicKey,expires:now+TRUST_MS};
            data.devices=[...data.devices.slice(-9),trusted];
          }
        }
        const token=crypto.randomUUID()+crypto.randomUUID();
        const expires=now+MAX_MS;
        data.sessions=[...data.sessions.slice(-19),{hash:await digest(token),origin,
          device:trusted?.id,until:now+IDLE_MS,expires}];
        await save();
        return Response.json({ok:true,session:token,expiresAt:Math.floor(expires/1000),
          device:trusted?.id,trustUntil:trusted?.expires});
      }
      const hash=await digest(session);
      const active=data.sessions.find(s=>s.origin===origin && s.hash===hash);
      if (!active) return deny("session_expired");
      if (action==="logout") {
        if (input.forget && active.device) {
          data.devices=data.devices.filter(d=>d.id!==active.device);
          data.sessions=data.sessions.filter(s=>s.device!==active.device);
        } else data.sessions=data.sessions.filter(s=>s!==active);
      } else if (action==="proxy" || action==="activity") active.until=now+IDLE_MS;
      else return deny("invalid_action",400);
      await save();
      return Response.json({ok:true});
    });
  }
}
