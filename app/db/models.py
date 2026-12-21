# Импорты ORM-моделей для регистрации в Base.metadata
from app.auth.models import AuthSession as AuthSession
from app.auth.models import OtpChallenge as OtpChallenge
from app.db.commands import IdempotencyRecord as IdempotencyRecord
from app.dispatch.models import DriverOffer as DriverOffer
from app.drivers.models import DriverPosition as DriverPosition
from app.drivers.models import DriverProfile as DriverProfile
from app.drivers.models import Vehicle as Vehicle
from app.notifications.models import OutboxEvent as OutboxEvent
from app.orders.models import Assignment as Assignment
from app.orders.models import Order as Order
from app.orders.models import OrderEvent as OrderEvent
from app.orders.models import TripQuote as TripQuote
from app.users.models import User as User
