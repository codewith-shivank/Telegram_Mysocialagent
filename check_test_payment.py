"""One local Standard Checkout test. Never opens a live database or enables live payments."""
import argparse
import asyncio
import logging
import os
import re
import secrets
from pathlib import Path

import uvicorn
from starlette.applications import Starlette
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse
from starlette.routing import Route

from billing import Billing
from membership import Denied, Ledger
from settings import load_settings

ORIGIN = "http://127.0.0.1:8794"
FOLDER = Path(__file__).resolve().parent/"private-data"/"checkout-check"/"sandbox"
USER = 1
PAGE = """<!doctype html>
<html lang="en"><meta charset="utf-8"><title>MySocialAgent · Sandbox checkout</title>
<style>body{margin:10vh auto;padding:20px;max-width:600px;background:#091922;color:white;
font:18px/1.6 system-ui}button{font:inherit;padding:10px 18px;cursor:pointer;border:0;
border-radius:8px;background:#75edc8}b{color:#75edc8}</style>
<b>MY SOCIAL AGENT · RAZORPAY TEST MODE</b>
<h1>Pro · ₹199 · 30 days</h1>
<p>Isolated test account. No real funds. Use only a Razorpay test payment method.</p>
<button id="go">Open test checkout</button>
<p id="state" role="status"></p>
<script src="https://checkout.razorpay.com/v1/checkout.js"></script>
<script>
const go=document.getElementById('go'),state=document.getElementById('state')
const say=t=>state.textContent=t
async function send(path,data){
 const response=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)})
 if(!response.ok)throw Error('Request failed. Check order status in the test CLI.')
 return response.json()
}
go.onclick=async()=>{
 go.disabled=true
 try{
  if(!window.Razorpay)throw Error('Checkout script unavailable.')
  const options=await send('/options',{})
  if(!options.key.startsWith('rzp_test_'))throw Error('Test mode required.')
  options.prefill={name:'Test customer',email:'qa@example.com',contact:'+919000090000',method:'netbanking'}
  options.handler=async result=>{
   say('Checking the payment against Razorpay…')
   try{
    const data=await send('/confirm',result)
    say('Verified checkout signature. Payment '+data.status+' · Access '+data.tier)
   }catch(e){say(e.message)}
  }
  options.modal={ondismiss:()=>{say('Checkout closed.');go.disabled=false}}
  const checkout=new Razorpay(options)
  checkout.on('payment.failed',()=>{say('Razorpay test payment failed.');go.disabled=false})
  checkout.open()
 }catch(e){say(e.message);go.disabled=false}
}
</script></html>"""


def require(condition, description):
    if not condition:
        raise Denied(description)


def current(b):
    row=b.sql("SELECT ref FROM orders ORDER BY rowid DESC LIMIT 1").fetchone()
    if not row:
        return None
    order=b.order(row["ref"])
    require(order["uid"]==USER and order["tier"]=="Pro" and order["days"]==30
            and order["currency"]=="INR" and order["amount"]==19900 and
            re.fullmatch("order_[A-Za-z0-9]+",order["external"] or ""),"Unexpected sandbox order.")
    return order


async def verify_order(b,row):
    remote=await b.api("orders/"+row["external"])
    require(remote["id"]==row["external"] and remote["receipt"]==row["ref"]
            and remote["currency"]=="INR" and remote["amount"]==row["amount"],"Test order mismatch.")
    return remote


async def serve(b,row,*,reserve=False):
    server=None
    page=PAGE if not reserve else PAGE.replace("Pro · ₹199 · 30 days","Test balance · ₹10 · No membership")
    require(row["amount"]==(1000 if reserve else 19900),"Unexpected checkout amount.")
    async def route(request):
        if request.headers.get("host")!=ORIGIN[7:]:
            return PlainTextResponse("Invalid host",403)
        if request.method=="GET":
            return HTMLResponse(page,headers={"X-Frame-Options":"DENY","Cache-Control":"no-store"})
        if (request.headers.get("origin")!=ORIGIN or request.headers.get("content-type")!="application/json"
            or not 0<int(request.headers.get("content-length","0"))<4096):
            return PlainTextResponse("Invalid request",403)
        try:
            if request.url.path=="/options":
                remote=await verify_order(b,row)
                require(remote["amount_paid"]==0 and remote["status"] in ("created","attempted"),"Already paid.")
                return JSONResponse({"key":b.key,"amount":row["amount"],"currency":"INR","name":"MySocialAgent",
                  "description":"Sandbox balance only" if reserve else "Pro test · 30 days","order_id":row["external"]})
            data=await request.json()
            data["ref"]=row["ref"]
            if reserve:
                from billing import verify
                pid=data["razorpay_payment_id"]
                require(row["external"]==data["razorpay_order_id"],"Reserve order mismatch.")
                verify(b.secret,f"{row['external']}|{pid}".encode(),data["razorpay_signature"])
                payment=await b.payment(row,pid)
                require(payment["status"]=="captured" and payment["captured"] is True,"Reserve not captured.")
                print("Test reserve captured. INR 10. No membership issued.",flush=True)
                server.should_exit=True
                return JSONResponse({"status":"captured","tier":"unchanged"})
            status=await b.confirmation(USER,data)
            b.sql("INSERT OR IGNORE INTO verified_callbacks VALUES(?)",(row["ref"],))
            print("Checkout signature valid. Provider payment status:",status,flush=True)
            server.should_exit=True
            return JSONResponse({"status":status,"tier":b.l.access(USER)["tier"]})
        except Exception as error:
            diagnostic(error)
            return PlainTextResponse("Could not verify test order",400)
    app=Starlette(routes=[Route("/",route),Route("/options",route,methods=["POST"]),
                          Route("/confirm",route,methods=["POST"])])
    server=uvicorn.Server(uvicorn.Config(app,host="127.0.0.1",port=8794,log_config=None,access_log=False,proxy_headers=False))
    async def stop():
        await asyncio.sleep(900)
        server.should_exit=True
    timer=asyncio.create_task(stop())
    try:
        print("Razorpay test order ready at",ORIGIN,flush=True)
        await server.serve()
    finally:
        timer.cancel()


async def run(b,action):
    b.l.register(USER)
    b.sql("CREATE TABLE IF NOT EXISTS verified_callbacks(ref TEXT PRIMARY KEY REFERENCES orders)")
    row=current(b)
    if action=="reserve":
        require(row and row["paid"] and row["status"] in ("paid","refunding","refund_review"),
                "A captured test payment is required first.")
        p=await b.payment(row,row["paid"])
        require(p["status"]=="captured" and not p["amount_refunded"] and 0<p["fee"]<1000,"Check provider balance.")
        b.sql("CREATE TABLE IF NOT EXISTS reserve_order(id INTEGER PRIMARY KEY CHECK(id=1), ref TEXT, external TEXT)")
        reserve=b.sql("SELECT * FROM reserve_order").fetchone()
        if not reserve:
            receipt=secrets.token_hex(12)
            order=await b.api("orders",{"amount":1000,"currency":"INR","receipt":receipt})
            require(re.fullmatch("order_[A-Za-z0-9]+",order["id"]),"Invalid reserve order.")
            b.sql("INSERT INTO reserve_order VALUES(1,?,?)",(receipt,order["id"]))
            reserve=b.sql("SELECT * FROM reserve_order").fetchone()
        reserve=dict(reserve,mode="test",currency="INR",amount=1000)
        result=await verify_order(b,reserve)
        if result["status"]=="paid":
            print("Sandbox reserve already paid. No additional checkout.")
        else:
            await serve(b,reserve,reserve=True)
        return
    if action=="checkout":
        if row is None or row["status"]=="refunded":
            require(b.l.plan("Pro")["inr30"]==199,"Unexpected sandbox price.")
            await b.checkout(USER,"Pro",30)
            row=current(b)
        require(row["status"] in ("failed","pending"),"Check the existing payment first.")
        await serve(b,row)
        return
    require(row is not None,"Run checkout first.")
    remote=await verify_order(b,row)
    print("Provider order:",remote["status"],"paid paise:",remote["amount_paid"])
    ref=row["ref"]
    if not row["paid"]:
        attempts=await b.api("orders/"+row["external"]+"/payments")
        matches=[item["id"] for item in attempts["items"] if item["status"] in ("captured","authorized","refunded")]
        require(len(matches)==1,"No unique successful payment to verify yet.")
        await b.reconcile(row,matches[0])
        row=b.order(ref)
    require(row["paid"],"Payment not captured yet.")
    pid=row["paid"]
    verified=b.sql("SELECT 1 FROM verified_callbacks WHERE ref=?",(ref,)).fetchone()
    print("Checkout signature verified:",bool(verified))
    if action=="refund":
        if row["status"]=="refunding" and not b.sql("SELECT 1 FROM razorpay_checks WHERE ref=?",(ref,)).fetchone():
            refunds=await b.api(f"payments/{pid}/refunds")
            if refunds.get("count")==0 and not refunds.get("items"):
                b.sql("UPDATE orders SET status='paid' WHERE ref=? AND status='refunding'",(ref,))
                row=b.order(ref)
        require(row["status"]=="paid" and b.l.access(USER)["tier"]=="Pro" and remote["amount_paid"]==19900
                and remote["status"]=="paid","No confirmed paid Pro term available for a new refund.")
        print("Requesting one full sandbox refund.",flush=True)
        await b.refund(ref,None)
    check=b.sql("SELECT * FROM razorpay_checks WHERE ref=?",(ref,)).fetchone()
    if check and check["refund_id"]:
        status=await b.refresh_refund(ref)
        print("Provider refund check:",status)
    p=await b.payment(row,pid)
    print("Provider payment:",p["status"],"INR paise:",p["amount"],"refunded paise:",p["amount_refunded"])
    tier=b.l.access(USER)["tier"]
    status=b.order(ref)["status"]
    print("Local order:",status,"access:",tier)
    grants=b.sql("SELECT count(*),sum(void) FROM grants WHERE source=?",("order:"+ref,)).fetchone()
    require(grants[0]==1,"Expected exactly one term.")
    if status=="paid" and action=="status":
        require(p["status"]=="captured" and p["captured"] and p["amount_refunded"]==0
                and tier=="Pro" and not grants[1],"Unverified capture.")
        print("PASS: captured and Pro active.")
    else:
        require(check and check["refund_id"] and status=="refunded" and p["status"]=="refunded"
                and p["amount_refunded"]==19900 and tier=="Basic" and grants[1]==1,
                "Refund is not yet fully verified. Re-run status only.")
        print("PASS: full refund processed and Basic restored.")


def diagnostic(error):
    response=getattr(error,"response",None)
    print("Sandbox:",type(error).__name__,getattr(response,"status_code",""),
          str(error) if isinstance(error,Denied) else "",flush=True)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("action",choices=["checkout","status","refund","reserve"])
    args=parser.parse_args()
    logging.disable(logging.CRITICAL)
    os.environ.update(PAYMENTS_MODE="test",RAZORPAY_ENABLED="true",STARS_ENABLED="false",
        RAZORPAY_MANUAL_CAPTURE="true",LIVE_PAYMENTS_APPROVED="false",PUBLIC_LAUNCH_APPROVED="false")
    load_settings()
    require(os.getenv("RAZORPAY_KEY_ID","").startswith("rzp_test_"),"Test credentials required.")
    ledger=Ledger(FOLDER)
    try:
        asyncio.run(run(Billing(ledger),args.action))
    finally:
        ledger.db.close()


if __name__=="__main__":
    try:
        main()
    except Exception as exc:
        diagnostic(exc)
        raise SystemExit(1) from None

