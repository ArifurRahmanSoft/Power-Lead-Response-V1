from sqlalchemy import Boolean, CheckConstraint, Identity, Index, Integer, String, text
from sqlalchemy.orm import Mapped, declared_attr, mapped_column

from app.core.database import Base


class LeadDropdownOption(Base):
    __abstract__ = True

    @declared_attr.directive
    def __table_args__(cls):
        table_name = cls.__tablename__
        return (
            CheckConstraint(
                "sort_order >= 1",
                name=f"ck_{table_name}_sort_order_positive",
            ),
            Index(
                f"ix_{table_name}_active_sort",
                "is_active",
                "sort_order",
                "id",
            ),
        )

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    code: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    label: Mapped[str] = mapped_column(String(200), nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False)
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("true"),
    )


class BestContactTimeOption(LeadDropdownOption):
    __tablename__ = "t_d_best_contact_time"


class PreferredLanguageOption(LeadDropdownOption):
    __tablename__ = "t_d_preferred_language"


class LeadSourceOption(LeadDropdownOption):
    __tablename__ = "t_d_lead_source"


class PrimaryConcernOption(LeadDropdownOption):
    __tablename__ = "t_d_primary_concern"


class InitialLeadStatusOption(LeadDropdownOption):
    __tablename__ = "t_d_initial_lead_status"


class ReferrerRoleOption(LeadDropdownOption):
    __tablename__ = "t_d_referrer_role"


class DiagnosisStatusOption(LeadDropdownOption):
    __tablename__ = "t_d_diagnosis_status"


class CurrentProviderStatusOption(LeadDropdownOption):
    __tablename__ = "t_d_current_provider_status"


class MedicationTrialStatusOption(LeadDropdownOption):
    __tablename__ = "t_d_medication_trial_status"


class PsychotherapyStatusOption(LeadDropdownOption):
    __tablename__ = "t_d_psychotherapy_status"


class PreviousTmsOption(LeadDropdownOption):
    __tablename__ = "t_d_previous_tms"


class InsuranceStatusOption(LeadDropdownOption):
    __tablename__ = "t_d_insurance_status"


class ImplantFlagOption(LeadDropdownOption):
    __tablename__ = "t_d_implant_flag"


class NeurologicalFlagOption(LeadDropdownOption):
    __tablename__ = "t_d_neurological_flag"


class SafetyFlagOption(LeadDropdownOption):
    __tablename__ = "t_d_safety_flag"


class NextActionOption(LeadDropdownOption):
    __tablename__ = "t_d_next_action"
