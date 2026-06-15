# core/views.py

from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.contrib.auth import login, logout, authenticate
from django.contrib import messages
from django.http import JsonResponse
from .models import Ride, Booking, SubscriptionPlan, UserSubscription, Review
from .forms import UserRegisterForm, RideForm, BookingForm, ReviewForm
import stripe
from django.conf import settings
from datetime import timedelta
from django.utils import timezone
# Add these imports at the top
from django.http import HttpResponse
from . import forms  # If you have a forms.py in your core app

stripe.api_key = settings.STRIPE_SECRET_KEY

def index(request):
    rides = Ride.objects.filter(is_active=True, departure_time__gte=timezone.now()).order_by('departure_time')[:6]
    return render(request, 'index.html', {'rides': rides})

@login_required
def dashboard(request):
    user = request.user
    upcoming_rides_as_driver = Ride.objects.filter(driver=user, is_active=True, departure_time__gte=timezone.now())
    upcoming_rides_as_passenger = Booking.objects.filter(passenger=user, ride__departure_time__gte=timezone.now(), status='confirmed').select_related('ride')
    
    try:
        subscription = UserSubscription.objects.get(user=user, is_active=True)
    except UserSubscription.DoesNotExist:
        subscription = None
    
    return render(request, 'dashboard.html', {
        'upcoming_rides_as_driver': upcoming_rides_as_driver,
        'upcoming_rides_as_passenger': upcoming_rides_as_passenger,
        'subscription': subscription
    })

def ride_list(request):
    departure = request.GET.get('departure', '')
    destination = request.GET.get('destination', '')
    date = request.GET.get('date', '')
    
    rides = Ride.objects.filter(is_active=True, departure_time__gte=timezone.now())
    
    if departure:
        rides = rides.filter(departure__icontains=departure)
    if destination:
        rides = rides.filter(destination__icontains=destination)
    if date:
        rides = rides.filter(departure_time__date=date)
    
    return render(request, 'ride_list.html', {'rides': rides})

def ride_detail(request, ride_id):
    ride = get_object_or_404(Ride, id=ride_id)
    if request.method == 'POST':
        if not request.user.is_authenticated:
            return redirect('login')
        
        form = BookingForm(request.POST)
        if form.is_valid():
            seats = form.cleaned_data['seats']
            if seats > ride.available_seats:
                messages.error(request, 'Not enough available seats.')
                return redirect('ride_detail', ride_id=ride_id)
            
            booking = Booking(
                ride=ride,
                passenger=request.user,
                seats_booked=seats,
                total_price=seats * ride.price_per_seat,
                status='confirmed'
            )
            booking.save()
            
            ride.available_seats -= seats
            ride.save()
            
            messages.success(request, 'Booking successful!')
            return redirect('dashboard')
    else:
        form = BookingForm()
    
    return render(request, 'ride_detail.html', {'ride': ride, 'form': form})

@login_required
def create_ride(request):
    if request.method == 'POST':
        form = RideForm(request.POST)
        if form.is_valid():
            ride = form.save(commit=False)
            ride.driver = request.user
            ride.save()
            messages.success(request, 'Ride created successfully!')
            return redirect('dashboard')
    else:
        form = RideForm()
    
    return render(request, 'create_ride.html', {'form': form})

def register(request):
    if request.method == 'POST':
        form = UserRegisterForm(request.POST)
        if form.is_valid():
            user = form.save()
            login(request, user)
            messages.success(request, 'Registration successful!')
            return redirect('dashboard')
    else:
        form = UserRegisterForm()
    
    return render(request, 'register.html', {'form': form})

def login_view(request):
    if request.method == 'POST':
        username = request.POST['username']
        password = request.POST['password']
        user = authenticate(request, username=username, password=password)
        if user is not None:
            login(request, user)
            return redirect('dashboard')
        else:
            messages.error(request, 'Invalid username or password.')
    
    return render(request, 'login.html')

@login_required
def logout_view(request):
    logout(request)
    return redirect('index')

@login_required
def subscription_plans(request):
    plans = SubscriptionPlan.objects.filter(is_active=True)
    user_subscription = None
    if request.user.is_authenticated:
        try:
            user_subscription = UserSubscription.objects.get(user=request.user, is_active=True)
        except UserSubscription.DoesNotExist:
            pass
    
    return render(request, 'subscription.html', {
        'plans': plans,
        'user_subscription': user_subscription,
        'stripe_public_key': settings.STRIPE_PUBLIC_KEY
    })

@login_required
def create_subscription(request, plan_id):
    plan = get_object_or_404(SubscriptionPlan, id=plan_id)
    
    # Check if user already has an active subscription
    existing_sub = UserSubscription.objects.filter(user=request.user, is_active=True).first()
    if existing_sub:
        messages.warning(request, 'You already have an active subscription.')
        return redirect('subscription_plans')
    
    try:
        # Create Stripe customer if not exists
        customer = stripe.Customer.list(email=request.user.email).data
        if not customer:
            customer = stripe.Customer.create(
                email=request.user.email,
                name=request.user.get_full_name() or request.user.username,
                metadata={'user_id': request.user.id}
            )
        else:
            customer = customer[0]
        
        # Create Stripe subscription
        subscription = stripe.Subscription.create(
            customer=customer.id,
            items=[{
                'price': plan.stripe_price_id,  # You need to set this up in Stripe
            }],
            payment_behavior='default_incomplete',
            expand=['latest_invoice.payment_intent'],
            metadata={
                'plan_id': plan.id,
                'user_id': request.user.id
            }
        )
        
        # Save subscription details in database
        user_subscription = UserSubscription(
            user=request.user,
            plan=plan,
            start_date=timezone.now(),
            end_date=timezone.now() + timedelta(days=plan.duration_days),
            is_active=False,  # Will be activated after payment confirmation via webhook
            stripe_subscription_id=subscription.id
        )
        user_subscription.save()
        
        return JsonResponse({
            'subscriptionId': subscription.id,
            'clientSecret': subscription.latest_invoice.payment_intent.client_secret,
        })
    except Exception as e:
        return JsonResponse({'error': str(e)}, status=400)

@login_required
def cancel_subscription(request):
    if request.method == 'POST':
        subscription = get_object_or_404(UserSubscription, user=request.user, is_active=True)
        
        try:
            # Cancel subscription in Stripe
            stripe.Subscription.delete(subscription.stripe_subscription_id)
            
            # Update in database
            subscription.is_active = False
            subscription.save()
            
            messages.success(request, 'Subscription cancelled successfully.')
        except Exception as e:
            messages.error(request, f'Error cancelling subscription: {str(e)}')
        
        return redirect('dashboard')
    
    return render(request, 'cancel_subscription.html')

def stripe_webhook(request):
    payload = request.body
    sig_header = request.META['HTTP_STRIPE_SIGNATURE']
    event = None
    
    try:
        event = stripe.Webhook.construct_event(
            payload, sig_header, settings.STRIPE_WEBHOOK_SECRET
        )
    except ValueError as e:
        # Invalid payload
        return HttpResponse(status=400)
    except stripe.error.SignatureVerificationError as e:
        # Invalid signature
        return HttpResponse(status=400)
    
    # Handle the event
    if event['type'] == 'invoice.payment_succeeded':
        invoice = event['data']['object']
        subscription_id = invoice['subscription']
        
        try:
            subscription = UserSubscription.objects.get(stripe_subscription_id=subscription_id)
            subscription.is_active = True
            subscription.save()
        except UserSubscription.DoesNotExist:
            pass
    
    return HttpResponse(status=200)