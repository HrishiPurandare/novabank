import re
from decimal import Decimal

from django.conf import settings
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view
from rest_framework import generics, permissions, status
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from payments import iso20022, limits, network, rules, services
from payments.errors import TransferRejected
from payments.models import Beneficiary, Transfer
from payments.serializers import (
    BeneficiarySerializer,
    ConfirmSerializer,
    LimitChangeRequestSerializer,
    LimitChangeSerializer,
    LimitsSerializer,
    TransferRequestSerializer,
    TransferSerializer,
)


class BeneficiaryList(generics.ListCreateAPIView):
    """List beneficiaries, or add one. Adding emails a 6-digit OTP; it stays PENDING until confirmed."""

    serializer_class = BeneficiarySerializer
    queryset = Beneficiary.objects.none()

    def get_queryset(self):
        return Beneficiary.objects.filter(owner=self.request.user)

    def perform_create(self, serializer):
        data = serializer.validated_data
        serializer.instance = services.add_beneficiary(
            self.request.user,
            name=data["name"],
            iban=data["iban"],
            nickname=data.get("nickname", ""),
            now=timezone.now(),
        )


class BeneficiaryDetail(generics.RetrieveDestroyAPIView):
    serializer_class = BeneficiarySerializer
    queryset = Beneficiary.objects.none()

    def get_queryset(self):
        return Beneficiary.objects.filter(owner=self.request.user)


class BeneficiaryConfirm(APIView):
    """Confirm a new beneficiary with the emailed code. Three wrong codes lock it."""

    @extend_schema(request=ConfirmSerializer, responses=BeneficiarySerializer)
    def post(self, request, pk: int):
        beneficiary = get_object_or_404(Beneficiary, pk=pk, owner=request.user)
        serializer = ConfirmSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        beneficiary = services.confirm_beneficiary(
            beneficiary, serializer.validated_data["otp"], timezone.now()
        )
        return Response(BeneficiarySerializer(beneficiary).data)


IDEMPOTENCY_HEADER = OpenApiParameter(
    "Idempotency-Key",
    OpenApiTypes.STR,
    OpenApiParameter.HEADER,
    required=True,
    description="A unique value per transfer (e.g. a UUID). A retry with the same key never pays twice.",
)


@extend_schema_view(
    get=extend_schema(
        parameters=[
            OpenApiParameter(
                "status", enum=[s.value for s in Transfer.Status], required=False,
                description="Only payments with this status.",
            )
        ]
    )
)  # fmt: skip
class TransferList(generics.ListAPIView):
    """Your transfers, newest first, optionally one status only. POST sends money."""

    serializer_class = TransferSerializer
    queryset = Transfer.objects.none()

    def get_queryset(self):
        transfers = Transfer.objects.filter(owner=self.request.user)
        wanted = self.request.query_params.get("status")
        if wanted is None:
            return transfers
        if wanted not in Transfer.Status.values:  # query parameters are user input: exact values only
            raise ValidationError({"status": ["Choose PENDING, COMPLETED or REJECTED."]})
        return transfers.filter(status=wanted)

    @extend_schema(
        request=TransferRequestSerializer,
        responses={201: TransferSerializer},
        parameters=[IDEMPOTENCY_HEADER],
    )
    def post(self, request):
        key = request.headers.get("Idempotency-Key", "").strip()
        if not key or len(key) > 64:
            raise TransferRejected(
                "idempotency_key_required", "Send an Idempotency-Key header (1-64 characters)."
            )
        serializer = TransferRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        transfer, replayed = services.create_transfer(
            request.user, serializer.validated_data, idempotency_key=key, now=timezone.now()
        )
        response = Response(TransferSerializer(transfer).data, status=status.HTTP_201_CREATED)
        if replayed:
            response["Idempotent-Replayed"] = "true"  # same answer as the first time, and no money moved
        return response


class TransferDetail(generics.RetrieveAPIView):
    serializer_class = TransferSerializer
    queryset = Transfer.objects.none()

    def get_queryset(self):
        return Transfer.objects.filter(owner=self.request.user)


class TransferPacs008(APIView):
    """The ISO 20022 pacs.008 message for a transfer to another bank (XML)."""

    @extend_schema(responses={(200, "application/xml"): OpenApiTypes.STR})
    def get(self, request, pk: int):
        transfer = get_object_or_404(Transfer, pk=pk, owner=request.user)
        if transfer.kind != Transfer.Kind.LOCAL:
            raise TransferRejected(
                "not_a_network_payment", "Only transfers to other banks have a pacs.008 message.", 409
            )
        # The bytes sent; payments made before 1.3.0 have none stored and are built again.
        sent = transfer.network_messages.filter(direction="OUT", kind="pacs.008").first()
        body = bytes(sent.body) if sent else iso20022.build_pacs008(transfer)
        response = HttpResponse(body, content_type="application/xml; charset=utf-8")
        response["Content-Disposition"] = f'inline; filename="pacs008-{transfer.reference}.xml"'
        return response


class CanDeliverPacs002(permissions.BasePermission):
    """Staff with this one permission. Registration can't grant it; only `create_operator` does."""

    def has_permission(self, request, view) -> bool:
        return request.user.has_perm("payments.deliver_pacs002")


# HTTP status for each reason a message is flagged or refused. Answers with no code are 200.
ANSWER_STATUS = {
    "contradicts_final_status": 409,
    "reason_conflict": 409,
    "msg_id_reused": 409,
    "unknown_status": 400,
    "unknown_payment": 400,
    "message_invalid": 400,
    "own_payment": 403,
    "too_large": 413,
}
ANSWER_TEXT = {
    "contradicts_final_status": "The payment already has the opposite result. Nothing changed; flagged.",
    "reason_conflict": "A second rejection on the other side of system failure. Nothing changed; flagged.",
    "msg_id_reused": "This MsgId was already used for a different message. Nothing changed.",
    "unknown_status": "Unknown status code. Nothing changed; flagged for staff.",
    "unknown_payment": "No payment to another bank matches this message. Nothing changed.",
    "message_invalid": "The message is not a valid pacs.002 for NovaBank. Nothing changed.",
    "own_payment": "Staff can't deliver a result for their own payment. Nothing changed.",
    "too_large": f"Messages are limited to {iso20022.MAX_INBOUND_BYTES} bytes. Nothing changed.",
}


class Pacs002Delivery(APIView):
    """Another bank's answer to a payment (ISO 20022 pacs.002 XML). Operators only."""

    permission_classes = [permissions.IsAuthenticated, CanDeliverPacs002]

    @extend_schema(
        request={"application/xml": OpenApiTypes.STR},
        responses={200: OpenApiTypes.OBJECT, 400: OpenApiTypes.OBJECT, 403: OpenApiTypes.OBJECT,
                   409: OpenApiTypes.OBJECT, 413: OpenApiTypes.OBJECT, 415: OpenApiTypes.OBJECT},
    )  # fmt: skip
    def post(self, request):
        now = timezone.now()
        if request.content_type.split(";")[0].strip().lower() != "application/xml":
            return Response(
                {"code": "unsupported_media_type", "detail": "Send the message as application/xml."}, 415
            )
        # Checked before the body is read: Django would otherwise buffer up to 2.5 MB first.
        declared = request.META.get("CONTENT_LENGTH") or "0"
        if not re.fullmatch(r"[0-9]{1,9}", declared):  # isdigit() also takes "²", which int() refuses
            result = network.refuse_unread(
                "message_invalid", "Content-Length is not a number.", request.user.email, now
            )
        elif int(declared) > iso20022.MAX_INBOUND_BYTES:
            result = network.refuse_unread("too_large", f"Content-Length {declared}", request.user.email, now)
        else:
            result = network.receive_pacs002(
                request.body, received_by=request.user.email, now=now, deliverer_id=request.user.pk
            )
        if result.code is None:
            transfer = result.transfer
            return Response(
                {"outcome": result.outcome, "reference": transfer.reference, "status": transfer.status}
            )
        body = {"outcome": result.outcome, "code": result.code, "detail": ANSWER_TEXT[result.code]}
        if result.detail:
            body["errors"] = result.detail
        return Response(body, ANSWER_STATUS[result.code])


# ---------- daily limit (F5a) ----------


class Limits(APIView):
    """Your daily limit, what you've used today (payments to other people only) and what's left."""

    @extend_schema(responses=LimitsSerializer)
    def get(self, request):
        now = timezone.now()
        limit = rules.daily_limit(request.user, now)
        used = rules.sent_today(request.user, now)
        data = {
            "daily_limit": limit,
            "used_today": used,
            "left_today": max(limit - used, Decimal("0")),
            "maximum": Decimal(settings.NOVABANK["MAX_DAILY_LIMIT"]),
            "scheduled": rules.scheduled_raise(request.user, now),
        }
        return Response(LimitsSerializer(data).data)


class LimitChangeList(APIView):
    """Ask for a new daily limit. Emails a 6-digit code; nothing changes until it is confirmed."""

    @extend_schema(request=LimitChangeRequestSerializer, responses={201: LimitChangeSerializer})
    def post(self, request):
        serializer = LimitChangeRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        change = limits.request_change(request.user, serializer.validated_data["amount"], timezone.now())
        return Response(LimitChangeSerializer(change).data, status=status.HTTP_201_CREATED)


class LimitChangeConfirm(APIView):
    """Confirm with the emailed code. A raise starts 12 h later, a lowering at once. 3 wrong codes cancel."""

    @extend_schema(request=ConfirmSerializer, responses=LimitChangeSerializer)
    def post(self, request, pk: int):
        serializer = ConfirmSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        change = limits.confirm_change(request.user, pk, serializer.validated_data["otp"], timezone.now())
        return Response(LimitChangeSerializer(change).data)


class LimitChangeCancel(APIView):
    """Cancel a raise that hasn't started yet. No code needed: the limit in force doesn't change."""

    @extend_schema(request=None, responses=LimitChangeSerializer)
    def post(self, request, pk: int):
        change = limits.cancel_change(request.user, pk, timezone.now())
        return Response(LimitChangeSerializer(change).data)
