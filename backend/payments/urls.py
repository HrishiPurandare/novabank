from django.urls import path

from payments.views import (
    BeneficiaryConfirm,
    BeneficiaryDetail,
    BeneficiaryList,
    LimitChangeCancel,
    LimitChangeConfirm,
    LimitChangeList,
    Limits,
    Pacs002Delivery,
    TransferDetail,
    TransferList,
    TransferPacs008,
)

beneficiary_urls = [
    path("", BeneficiaryList.as_view(), name="beneficiary-list"),
    path("<int:pk>/", BeneficiaryDetail.as_view(), name="beneficiary-detail"),
    path("<int:pk>/confirm/", BeneficiaryConfirm.as_view(), name="beneficiary-confirm"),
]
transfer_urls = [
    path("", TransferList.as_view(), name="transfer-list"),
    path("<int:pk>/", TransferDetail.as_view(), name="transfer-detail"),
    path("<int:pk>/pacs008/", TransferPacs008.as_view(), name="transfer-pacs008"),
]
network_urls = [
    path("pacs002/", Pacs002Delivery.as_view(), name="network-pacs002"),
]
limit_urls = [
    path("", Limits.as_view(), name="limits"),
    path("changes/", LimitChangeList.as_view(), name="limit-change-list"),
    path("changes/<int:pk>/confirm/", LimitChangeConfirm.as_view(), name="limit-change-confirm"),
    path("changes/<int:pk>/cancel/", LimitChangeCancel.as_view(), name="limit-change-cancel"),
]
