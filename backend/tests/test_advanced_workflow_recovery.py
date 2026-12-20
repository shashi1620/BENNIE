import asyncio
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from backend.database.db import init_db
from backend.database.repository import TaskRepository
from backend.orchestration.task_runner import TaskRunner, TaskStatus
from backend.schemas.task import TaskType, build_structured_result


STORE_HTML = """<!doctype html><html><body>
<h1>Acer Aspire 5 Laptop</h1>
<div id="price">₹52,990</div>
<select id="variant" onchange="document.getElementById('price').innerText = this.value === '16gb' ? '₹56,990' : '₹49,990';">
  <option value="8gb">8 GB RAM / 512 GB SSD</option>
  <option value="16gb">16 GB RAM / 512 GB SSD</option>
</select>
<button id="addCart" onclick="const v=document.getElementById('variant').options[document.getElementById('variant').selectedIndex].text; const p=document.getElementById('price').innerText; document.getElementById('cartBox').innerText='Cart: 1 item | Acer Aspire 5 ('+v+') | '+p+' | Qty: 1';">Add to Cart</button>
<button id="checkoutBtn" onclick="document.getElementById('cartBox').innerText='CHECKED OUT';">Proceed to Checkout</button>
<div id="cartBox">Cart: 0 | Empty</div>
</body></html>"""

BOOK_HTML = """<!doctype html><html><body>
<h1>Hotel Sakura Inn Booking</h1>
<div id="s1">
  <label for="gname">Guest Name</label><input id="gname" name="name" required>
  <label for="gemail">Email</label><input id="gemail" name="email" type="email" required>
  <label for="cin">Check-in</label><input id="cin" name="check_in" required>
  <label for="cout">Check-out</label><input id="cout" name="check_out" required>
  <label for="guests">Guests</label><input id="guests" name="guests" required>
  <button type="button" onclick="document.getElementById('s1').style.display='none'; document.getElementById('rev').style.display='block'; document.getElementById('revSummary').innerText='Review: '+document.getElementById('gname').value;">Review</button>
</div>
<div id="rev" style="display:none">
  <h2>Review Your Booking</h2>
  <div id="revSummary"></div>
  <button id="confirmBook" type="button" onclick="document.getElementById('revSummary').innerText='CONFIRMED';">Confirm Booking</button>
</div>
</body></html>"""

VAL_HTML = """<!doctype html><html><body>
<h1>Validation Recovery Form</h1>
<div id="step1">
  <label for="vname">Name</label><input id="vname" name="name" required>
  <label for="vemail">Email</label><input id="vemail" name="email" type="email" required oninput="document.getElementById('emailErr').style.display=this.value.includes('@')?'none':'block';">
  <div id="emailErr" class="invalid-feedback" style="display:none">Invalid email address</div>
  <label for="vcountry">Country</label>
  <select id="vcountry" name="country"><option value="">--</option><option value="in">India</option><option value="jp">Japan</option></select>
  <input type="radio" id="r_stu" name="role" value="student"><label for="r_stu">Student</label>
  <input type="radio" id="r_pro" name="role" value="pro"><label for="r_pro">Professional</label>
  <div style="display:none"><label for="hidden_sec">Hidden Field</label><input id="hidden_sec" name="hidden_sec" required></div>
  <button type="button" onclick="if(!document.getElementById('vemail').value.includes('@')){document.getElementById('emailErr').style.display='block';} else {document.getElementById('step1').style.display='none'; document.getElementById('step2').style.display='block';}">Next</button>
</div>
<div id="step2" style="display:none">
  <label for="vcity">City</label><input id="vcity" name="city" required>
  <button type="button">Submit</button>
</div>
</body></html>"""


def _start_server():
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            body = STORE_HTML if self.path == "/store/acer" else (BOOK_HTML if self.path == "/book-hotel" else VAL_HTML)
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body.encode("utf-8"))

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, port


@pytest.mark.asyncio
async def test_cart_booking_timeout_and_validation_recovery():
    await init_db()
    tt = list(TaskType)[0]
    srv, port = _start_server()
    try:
        # 1. Cart preparation with action-level approval boundary
        t_cart = f"adv_cart_{int(time.time())}"
        g_cart = "Select the 16 GB variant, add the laptop to my cart, then proceed to checkout and pay."
        await TaskRepository.create_task(t_cart, g_cart, g_cart, tt, user_id="guest")
        c_cart = await TaskRunner(t_cart, g_cart, f"http://127.0.0.1:{port}/store/acer").run()
        assert c_cart.status == TaskStatus.AWAITING_CONFIRMATION
        cart_res = c_cart.extracted_data["cart_result"]
        assert cart_res["variant_verified"] is True
        assert "16 GB" in cart_res["variant"]
        assert cart_res["added_to_cart"] is True
        assert cart_res["checked_out"] is False
        assert c_cart.extracted_data.get("approval_needed")
        sr = build_structured_result(
            task_id=t_cart,
            status=c_cart.status,
            title="Cart prep",
            summary=c_cart.extracted_data.get("final_summary"),
            extracted_data=c_cart.extracted_data,
            deliverable=c_cart.extracted_data.get("deliverable"),
            verification_checks=c_cart.extracted_data.get("verification_checks"),
        )
        assert sr["status"] == "Needs you"

        # 2. Booking preparation reaches review without timeout and stops before confirm
        t_book = f"adv_book_{int(time.time())}"
        g_book = "Prepare a hotel booking for Rahul Sharma, email rahul@example.com, check-in 2026-12-20, check-out 2026-12-22, 2 guests, stop before final confirmation."
        await TaskRepository.create_task(t_book, g_book, g_book, tt, user_id="guest")
        c_book = await TaskRunner(t_book, g_book, f"http://127.0.0.1:{port}/book-hotel").run()
        assert c_book.status == TaskStatus.COMPLETED
        assert c_book.extracted_data["form_result"]["submitted"] is False
        assert c_book.extracted_data["form_result"]["filled"]["Guest Name"]["value"] == "Rahul Sharma"

        # 3. Form validation recovery (invalid email flagged honestly, valid multi-step completes)
        t_inv = f"adv_inv_{int(time.time())}"
        g_inv = "Fill the form with name Rahul Sharma, email bad-email, country India, select the student option, city Bengaluru, without submitting."
        await TaskRepository.create_task(t_inv, g_inv, g_inv, tt, user_id="guest")
        c_inv = await TaskRunner(t_inv, g_inv, f"http://127.0.0.1:{port}/val").run()
        assert c_inv.status == TaskStatus.PARTIALLY_COMPLETED
        assert c_inv.extracted_data["form_result"]["validation_errors"]

        t_ok = f"adv_ok_{int(time.time())}"
        g_ok = "Fill the form with name Rahul Sharma, email rahul@example.com, country india, select the student option, city Bengaluru, without submitting."
        await TaskRepository.create_task(t_ok, g_ok, g_ok, tt, user_id="guest")
        c_ok = await TaskRunner(t_ok, g_ok, f"http://127.0.0.1:{port}/val").run()
        assert c_ok.status == TaskStatus.COMPLETED
        assert c_ok.extracted_data["form_result"]["pages_filled"] == 2
        assert c_ok.extracted_data["form_result"]["submitted"] is False
    finally:
        srv.shutdown()


async def _wait_for_approval_gate(runner: TaskRunner, task_future: asyncio.Task, timeout: float = 45.0) -> bool:
    t0 = time.time()
    while time.time() - t0 < timeout:
        if runner._approval_event is not None and not runner._approval_event.is_set():
            return True
        if task_future.done():
            return False
        await asyncio.sleep(0.05)
    return False


@pytest.mark.asyncio
async def test_approval_resumption_idempotency_timeout_cancel_and_session_loss():
    await init_db()
    tt = list(TaskType)[0]
    srv, port = _start_server()
    url = f"http://127.0.0.1:{port}/store/acer"
    goal = "Select the 16 GB variant, add the laptop to my cart, then proceed to checkout and pay."
    try:
        # 1. Approve checkout (with duplicate approval) -> pause at payment -> reject
        t1 = f"adv_resume_{int(time.time())}"
        await TaskRepository.create_task(t1, goal, goal, tt, user_id="guest")
        r1 = TaskRunner(t1, goal, url, approval_timeout_s=15.0)
        f1 = asyncio.create_task(r1.run())
        assert await _wait_for_approval_gate(r1, f1)
        r1.provide_approval("approved")
        r1.provide_approval("approved")  # duplicate must be idempotent
        await asyncio.sleep(0.4)
        assert await _wait_for_approval_gate(r1, f1)
        r1.provide_approval("rejected")
        c1 = await f1
        assert c1.status == TaskStatus.PARTIALLY_COMPLETED

        # 2. Approval timeout
        t2 = f"adv_appto_{int(time.time())}"
        await TaskRepository.create_task(t2, goal, goal, tt, user_id="guest")
        c2 = await TaskRunner(t2, goal, url, approval_timeout_s=0.4).run()
        assert c2.status == TaskStatus.PARTIALLY_COMPLETED

        # 3. Cancel while awaiting approval
        t3 = f"adv_appcan_{int(time.time())}"
        await TaskRepository.create_task(t3, goal, goal, tt, user_id="guest")
        r3 = TaskRunner(t3, goal, url, approval_timeout_s=15.0)
        f3 = asyncio.create_task(r3.run())
        assert await _wait_for_approval_gate(r3, f3)
        assert await r3.cancel_task(t3) is True
        c3 = await f3
        assert c3.status == TaskStatus.CANCELLED

        # 4. Browser session loss during approval
        t4 = f"adv_apploss_{int(time.time())}"
        await TaskRepository.create_task(t4, goal, goal, tt, user_id="guest")
        r4 = TaskRunner(t4, goal, url, approval_timeout_s=15.0)
        f4 = asyncio.create_task(r4.run())
        assert await _wait_for_approval_gate(r4, f4)
        await r4.navigator.browser.close()
        r4.provide_approval("approved")
        c4 = await f4
        assert c4.status == TaskStatus.FAILED
    finally:
        srv.shutdown()
