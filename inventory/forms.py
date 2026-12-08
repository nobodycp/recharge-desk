from django import forms
from django.utils.translation import gettext_lazy as _

from companies.models import ProductLine
from customers.models import Customer
from inventory.line_utils import distinct_sim_product_lines
from inventory.models import SimStockBalance


def _sim_line_queryset():
    ids = [line.pk for line in distinct_sim_product_lines()]
    return ProductLine.objects.filter(pk__in=ids).order_by("name")


def _sim_line_label(line: ProductLine) -> str:
    return line.name


class ReceiveMainStockForm(forms.Form):
    product_line = forms.ModelChoiceField(
        label=_("Product line"),
        queryset=ProductLine.objects.none(),
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )
    quantity = forms.IntegerField(
        label=_("Quantity"),
        min_value=1,
        widget=forms.NumberInput(attrs={"class": "form-control form-control-sm", "min": "1"}),
    )
    notes = forms.CharField(
        label=_("Notes"),
        required=False,
        widget=forms.TextInput(
            attrs={"class": "form-control form-control-sm", "autocomplete": "off"}
        ),
    )
    serials = forms.CharField(
        label=_("Serial numbers (optional)"),
        required=False,
        widget=forms.Textarea(
            attrs={
                "class": "form-control form-control-sm font-monospace rd-inv-serials-input",
                "rows": 1,
                "autocomplete": "off",
                "placeholder": _("One serial or ICCID per line; count must match quantity."),
            }
        ),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["product_line"].queryset = _sim_line_queryset()
        self.fields["product_line"].label_from_instance = _sim_line_label


class AllocateToCustomerForm(forms.Form):
    customer = forms.ModelChoiceField(
        label=_("Customer"),
        queryset=Customer.objects.filter(is_active=True).order_by("name"),
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )
    product_line = forms.ModelChoiceField(
        label=_("Product line"),
        queryset=ProductLine.objects.none(),
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )
    quantity = forms.IntegerField(
        label=_("Quantity"),
        min_value=1,
        widget=forms.NumberInput(attrs={"class": "form-control form-control-sm", "min": "1"}),
    )
    notes = forms.CharField(
        label=_("Notes"),
        required=False,
        widget=forms.TextInput(
            attrs={"class": "form-control form-control-sm", "autocomplete": "off"}
        ),
    )
    serials = forms.CharField(
        label=_("Serial numbers (optional)"),
        required=False,
        help_text=_("One serial or ICCID per line; count must match quantity."),
        widget=forms.Textarea(
            attrs={
                "class": "form-control form-control-sm font-monospace rd-inv-serials-input",
                "rows": 1,
                "autocomplete": "off",
                "placeholder": _("One per line"),
            }
        ),
    )

    def __init__(self, *args, hide_customer=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["product_line"].queryset = _sim_line_queryset()
        self.fields["product_line"].label_from_instance = _sim_line_label
        if hide_customer:
            self.fields["customer"].widget = forms.HiddenInput(
                attrs={"id": "id_allocate_customer"}
            )


class ReturnFromCustomerForm(forms.Form):
    product_line = forms.ModelChoiceField(
        label=_("Product line"),
        queryset=ProductLine.objects.none(),
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )
    quantity = forms.IntegerField(
        label=_("Quantity"),
        min_value=1,
        widget=forms.NumberInput(attrs={"class": "form-control form-control-sm", "min": "1"}),
    )
    notes = forms.CharField(
        label=_("Notes"),
        required=False,
        widget=forms.TextInput(
            attrs={"class": "form-control form-control-sm", "autocomplete": "off"}
        ),
    )
    serials = forms.CharField(
        label=_("Serial numbers (optional)"),
        required=False,
        help_text=_("One serial or ICCID per line; count must match quantity."),
        widget=forms.Textarea(
            attrs={
                "class": "form-control form-control-sm font-monospace rd-inv-serials-input",
                "rows": 1,
                "autocomplete": "off",
                "placeholder": _("One per line"),
            }
        ),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["product_line"].queryset = _sim_line_queryset()
        self.fields["product_line"].label_from_instance = _sim_line_label


class TransferToCustomerForm(forms.Form):
    """Move stock from one customer (``source``) straight to another."""

    PICK_RECEIVER = _("Choose the receiving customer from the suggestions.")

    to_customer = forms.ModelChoiceField(
        label=_("Receiving customer"),
        queryset=Customer.objects.filter(is_active=True),
        widget=forms.HiddenInput(attrs={"id": "id_transfer_to_customer"}),
        error_messages={"required": PICK_RECEIVER, "invalid_choice": PICK_RECEIVER},
    )
    to_customer_name = forms.CharField(
        label=_("Receiving customer"),
        required=False,
        widget=forms.TextInput(
            attrs={
                "class": "form-control form-control-sm",
                "id": "id_transfer_to_customer_search",
                "autocomplete": "off",
                "placeholder": _("Type customer name…"),
            }
        ),
    )
    product_line = forms.ModelChoiceField(
        label=_("Product line"),
        queryset=ProductLine.objects.none(),
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )
    quantity = forms.IntegerField(
        label=_("Quantity"),
        min_value=1,
        widget=forms.NumberInput(attrs={"class": "form-control form-control-sm", "min": "1"}),
    )
    notes = forms.CharField(
        label=_("Notes"),
        required=False,
        widget=forms.TextInput(
            attrs={"class": "form-control form-control-sm", "autocomplete": "off"}
        ),
    )
    serials = forms.CharField(
        label=_("Serial numbers (optional)"),
        required=False,
        help_text=_("One serial or ICCID per line; count must match quantity."),
        widget=forms.Textarea(
            attrs={
                "class": "form-control form-control-sm font-monospace rd-inv-serials-input",
                "rows": 1,
                "autocomplete": "off",
                "placeholder": _("One per line"),
            }
        ),
    )

    def __init__(self, *args, source, **kwargs):
        # Shares a page with the "Return to main" form, which has the same field names.
        kwargs.setdefault("auto_id", "id_transfer_%s")
        super().__init__(*args, **kwargs)
        self.source = source
        self.available = dict(
            SimStockBalance.objects.filter(
                location=SimStockBalance.Location.CUSTOMER,
                customer=source,
                quantity__gt=0,
            ).values_list("product_line_id", "quantity")
        )
        line_field = self.fields["product_line"]
        line_field.queryset = ProductLine.objects.filter(pk__in=self.available).order_by("name")
        line_field.label_from_instance = self._line_label
        if len(self.available) == 1:
            # Nothing to choose between, so do not make the user pick.
            line_field.empty_label = None
            line_field.initial = next(iter(self.available))

    def _line_label(self, line: ProductLine) -> str:
        return f"{line.name} ({self.available.get(line.pk, 0)})"

    @property
    def has_stock(self) -> bool:
        return bool(self.available)

    def clean_to_customer(self):
        receiver = self.cleaned_data["to_customer"]
        if receiver.pk == self.source.pk:
            raise forms.ValidationError(
                _("Choose a different customer — the stock is already with this one.")
            )
        return receiver

    def clean(self):
        cleaned = super().clean()
        receiver = cleaned.get("to_customer")
        typed = (cleaned.get("to_customer_name") or "").strip()
        # The id comes from the suggestion list and the name is what the user
        # sees. If the name was edited after picking, the two disagree and the
        # stock would go to a customer the user is not looking at.
        if receiver and typed and typed.casefold() != receiver.name.strip().casefold():
            self.add_error("to_customer", self.PICK_RECEIVER)
        line = cleaned.get("product_line")
        qty = cleaned.get("quantity")
        if line and qty:
            available = self.available.get(line.pk, 0)
            if qty > available:
                self.add_error(
                    "quantity",
                    _("Only %(available)s available.") % {"available": available},
                )
        return cleaned


class SimCardSearchForm(forms.Form):
    q = forms.CharField(
        label=_("Serial or ICCID"),
        required=False,
        widget=forms.TextInput(
            attrs={"placeholder": _("Search serial / ICCID…")}
        ),
    )


class SetBalanceQuantityForm(forms.Form):
    quantity = forms.IntegerField(
        label=_("New quantity"),
        min_value=0,
        widget=forms.NumberInput(attrs={"class": "form-control", "min": "0"}),
    )
    reason = forms.CharField(
        label=_("Reason"),
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 2}),
    )


class ClearBalanceForm(forms.Form):
    reason = forms.CharField(
        label=_("Reason"),
        required=False,
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 2}),
    )


class AdjustBalanceForm(forms.Form):
    signed_delta = forms.IntegerField(
        label=_("Adjustment (+/-)"),
        widget=forms.NumberInput(attrs={"class": "form-control"}),
    )
    reason = forms.CharField(
        label=_("Reason"),
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 2}),
    )


class MarkDamagedForm(forms.Form):
    quantity = forms.IntegerField(
        label=_("Quantity"),
        min_value=1,
        widget=forms.NumberInput(attrs={"class": "form-control", "min": "1"}),
    )
    notes = forms.CharField(
        label=_("Notes"),
        required=False,
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 2}),
    )


class ManualSaleForm(forms.Form):
    quantity = forms.IntegerField(
        label=_("Quantity"),
        min_value=1,
        widget=forms.NumberInput(attrs={"class": "form-control", "min": "1"}),
    )
    notes = forms.CharField(
        label=_("Notes"),
        required=False,
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 2}),
    )


class EditBalanceQuantityForm(forms.Form):
    quantity = forms.IntegerField(
        label=_("New quantity"),
        min_value=0,
        widget=forms.NumberInput(attrs={"class": "form-control", "min": "0"}),
    )
    notes = forms.CharField(
        label=_("Notes"),
        required=False,
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 2}),
    )


class MovementFilterForm(forms.Form):
    movement_type = forms.ChoiceField(
        label=_("Movement type"),
        required=False,
        choices=[("", _("All"))],
        widget=forms.Select(),
    )
    product_line = forms.ModelChoiceField(
        label=_("Product line"),
        queryset=ProductLine.objects.none(),
        required=False,
        widget=forms.Select(),
    )
    customer = forms.CharField(
        label=_("Customer"),
        required=False,
        help_text=_("Type part of the name — finds any matching customer."),
        widget=forms.TextInput(
            attrs={
                "autocomplete": "off",
                "placeholder": _("Type customer name…"),
            }
        ),
    )
    date_from = forms.DateField(
        label=_("Date from"),
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    date_to = forms.DateField(
        label=_("Date to"),
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
    )

    def __init__(self, *args, **kwargs):
        from inventory.models import SimStockMovement

        super().__init__(*args, **kwargs)
        self.fields["movement_type"].choices = [("", _("All"))] + list(
            SimStockMovement.MovementType.choices
        )
        self.fields["product_line"].queryset = _sim_line_queryset()
        self.fields["product_line"].label_from_instance = _sim_line_label


class CustomerStockFilterForm(forms.Form):
    q = forms.CharField(
        label=_("Search"),
        required=False,
        widget=forms.TextInput(
            attrs={
                "class": "form-control form-control-sm",
                "id": "id_inv_customer_q",
                "autocomplete": "off",
                "placeholder": _("Customer name…"),
            }
        ),
    )
    product_line = forms.ModelChoiceField(
        label=_("Product line"),
        queryset=ProductLine.objects.none(),
        required=False,
        widget=forms.Select(attrs={"class": "form-select"}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["product_line"].queryset = _sim_line_queryset()
        self.fields["product_line"].label_from_instance = _sim_line_label
