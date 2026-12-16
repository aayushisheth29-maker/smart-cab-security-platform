import React, { useCallback, useEffect, useState } from 'react';
import { CheckCircle2, CreditCard, Loader2 } from 'lucide-react';
import { apiFetch, tripHeaders } from '../api';

const CHECKOUT_SRC = 'https://checkout.razorpay.com/v1/checkout.js';

// One /api/payments/config lookup per page load, shared by every Pay button.
let configPromise = null;
function loadPaymentConfig() {
  if (!configPromise) {
    configPromise = apiFetch('/api/payments/config').catch(() => {
      configPromise = null; // allow a retry later
      return { enabled: false };
    });
  }
  return configPromise;
}

function loadCheckoutScript() {
  if (typeof window === 'undefined') return Promise.reject(new Error('Payments need a browser.'));
  if (window.Razorpay) return Promise.resolve(window.Razorpay);
  return new Promise((resolve, reject) => {
    const existing = document.querySelector(`script[src="${CHECKOUT_SRC}"]`);
    const script = existing || document.createElement('script');
    script.addEventListener('load', () => (window.Razorpay
      ? resolve(window.Razorpay)
      : reject(new Error('Payment window failed to start.'))), { once: true });
    script.addEventListener('error', () => reject(new Error(
      'Could not load the payment window. Check your connection or ad-blocker and try again.')), { once: true });
    if (!existing) {
      script.src = CHECKOUT_SRC;
      script.async = true;
      document.body.appendChild(script);
    }
  });
}

function savedUser() {
  try { return JSON.parse(localStorage.getItem('smartcab_user') || 'null') || {}; } catch (e) { return {}; }
}

/**
 * "Pay ₹xxx" button for a ride. Works for logged-in riders AND guests (guests
 * authorise with the ride's secret token saved at booking time).
 *
 * The amount is never sent from the browser — the server charges the ride's
 * own fare. Renders nothing when online payments are not configured or the
 * ride cannot be fetched (e.g. an offline/local booking).
 *
 * Props: tripId (required) · trip (optional {fare, paymentStatus} to skip a
 * fetch) · onPaid(result) · className
 */
export default function PayButton({ tripId, trip: tripProp, onPaid, className = '' }) {
  const [phase, setPhase] = useState(tripProp?.paymentStatus === 'PAID' ? 'paid' : 'loading');
  const [fare, setFare] = useState(tripProp?.fare ?? null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');

  useEffect(() => {
    let cancelled = false;
    if (tripId == null) { setPhase('hidden'); return undefined; }
    (async () => {
      const config = await loadPaymentConfig();
      if (cancelled) return;
      if (!config?.enabled) { setPhase('hidden'); return; }
      try {
        const trip = tripProp || await apiFetch(`/api/trips/${tripId}`, { headers: tripHeaders(tripId) });
        if (cancelled) return;
        setFare(trip.fare ?? null);
        if (trip.status === 'CANCELLED') setPhase('hidden');
        else setPhase(trip.paymentStatus === 'PAID' ? 'paid' : 'unpaid');
      } catch (e) {
        if (!cancelled) setPhase('hidden');
      }
    })();
    return () => { cancelled = true; };
  }, [tripId, tripProp]);

  const pay = useCallback(async () => {
    setBusy(true);
    setMessage('');
    try {
      const order = await apiFetch('/api/payments/create-order', {
        method: 'POST',
        headers: tripHeaders(tripId),
        body: JSON.stringify({ tripId }),
      });
      const Razorpay = await loadCheckoutScript();
      const user = savedUser();

      const checkout = new Razorpay({
        key: order.keyId,
        amount: order.amount,
        currency: order.currency,
        order_id: order.orderId,
        name: 'Smart Security AI Cab',
        description: order.description,
        prefill: { name: user.name || '', email: user.email || '', contact: user.phone || '' },
        theme: { color: '#0f172a' },
        modal: { ondismiss: () => setBusy(false) },
        handler: async (response) => {
          try {
            const result = await apiFetch('/api/payments/verify', {
              method: 'POST',
              headers: tripHeaders(tripId),
              body: JSON.stringify({
                tripId,
                razorpay_order_id: response.razorpay_order_id,
                razorpay_payment_id: response.razorpay_payment_id,
                razorpay_signature: response.razorpay_signature,
              }),
            });
            setPhase('paid');
            if (onPaid) onPaid(result);
          } catch (err) {
            // Money may have moved: the signed webhook will still mark the ride paid.
            setMessage('Payment received — confirmation is taking a moment. Refresh in a few seconds.');
          } finally {
            setBusy(false);
          }
        },
      });
      checkout.on('payment.failed', (resp) => {
        setMessage(resp?.error?.description || 'Payment failed. You have not been charged — please try again.');
        setBusy(false);
      });
      checkout.open();
    } catch (err) {
      setMessage(err.message || 'Could not start the payment.');
      setBusy(false);
    }
  }, [tripId, onPaid]);

  if (phase === 'hidden' || phase === 'loading') return null;

  if (phase === 'paid') {
    return (
      <div className={`flex items-center justify-center gap-2 rounded-xl bg-green-50 border border-green-200 text-green-700 font-bold text-sm py-2.5 ${className}`}>
        <CheckCircle2 className="h-4 w-4" /> Paid{fare != null ? ` ₹${fare}` : ''}
      </div>
    );
  }

  return (
    <div className={className}>
      <button
        type="button"
        onClick={pay}
        disabled={busy}
        className="w-full flex items-center justify-center gap-2 bg-blue-600 hover:bg-blue-700 disabled:opacity-60 text-white font-bold py-3 rounded-xl transition"
      >
        {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <CreditCard className="h-4 w-4" />}
        {busy ? 'Opening secure payment…' : `Pay${fare != null ? ` ₹${fare}` : ''} online`}
      </button>
      <p className="text-[11px] text-slate-400 mt-1.5 text-center">UPI · Cards · Netbanking · Wallets — secured by Razorpay</p>
      {message && <p role="alert" className="text-xs text-red-600 mt-1.5 text-center">{message}</p>}
    </div>
  );
}
