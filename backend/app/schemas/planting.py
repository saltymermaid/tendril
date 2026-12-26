"""Planting Pydantic schemas."""

from datetime import date

from pydantic import BaseModel


class PlantingBase(BaseModel):
    container_id: int
    variety_id: int
    square_x: int
    square_y: int
    square_width: int = 1
    square_height: int = 1
    tower_level: int | None = None
    start_date: date
    end_date: date
    seed_start_date: date | None = None  # When the seed was started, if transplanted
    planting_method: str | None = None  # direct_sow, transplant
    quantity: int | None = None
    start_id: int | None = None  # Plant Start this was transplanted from, if any
    is_companion: bool = False  # Tucked in around another planting, sharing its square


class PlantingCreate(PlantingBase):
    pass


class PlantingUpdate(BaseModel):
    # Position — any of these moves the planting (see move_planting_in_place)
    container_id: int | None = None
    square_x: int | None = None
    square_y: int | None = None
    tower_level: int | None = None
    start_date: date | None = None
    end_date: date | None = None
    seed_start_date: date | None = None
    planting_method: str | None = None
    quantity: int | None = None
    is_companion: bool | None = None
    status: str | None = None  # not_started, in_progress, complete
    removal_reason: str | None = None


class ActivatePlanting(BaseModel):
    """Request body for activating a planting (Not Started → In Progress)."""
    actual_start_date: date | None = None  # Defaults to today if not provided
    # If something is still growing on these squares, mark it complete (as of the planting
    # day) with this removal reason. Without it, activating is refused while it's there.
    replace_reason: str | None = None


class CompletePlanting(BaseModel):
    """Request body for completing a planting (In Progress → Complete)."""
    removal_reason: str  # harvest_complete, died, pulled_early, pest_disease, other
    actual_end_date: date | None = None  # Defaults to today if not provided
    notes: str | None = None


class LifecyclePhaseResponse(BaseModel):
    """Computed lifecycle phase information."""
    phase: str  # germination, growing, harvesting, not_started, complete
    phase_display: str  # Human-readable label
    day_number: int
    total_days: int
    phase_day: int
    phase_total_days: int
    progress_percent: float


class NextPlantingResponse(BaseModel):
    """A planned planting waiting for an overdue planting's squares."""

    id: int
    variety_name: str | None = None
    start_date: date


class PlantingResponse(BaseModel):
    id: int
    user_id: int
    container_id: int
    variety_id: int
    square_x: int
    square_y: int
    square_width: int
    square_height: int
    tower_level: int | None = None
    start_date: date
    end_date: date
    seed_start_date: date | None = None
    status: str
    planting_method: str | None = None
    quantity: int | None = None
    removal_reason: str | None = None
    start_id: int | None = None
    is_companion: bool = False
    estimated_end_date: date | None = None  # The estimate when it went in; end_date becomes the actual
    first_harvest_date: date | None = None  # Earliest logged harvest event
    days_to_first_harvest: int | None = None  # From seed; None if the seed date isn't known

    # Joined fields
    variety_name: str | None = None
    category_name: str | None = None
    category_color: str | None = None
    category_icon_svg: str | None = None
    container_name: str | None = None

    # Lifecycle phase (computed)
    lifecycle: LifecyclePhaseResponse | None = None

    # Still in_progress on/after its estimated end_date — it stays in the ground until completed
    overdue: bool = False
    # The earliest planned planting waiting on this overdue planting's squares
    next_planting: NextPlantingResponse | None = None

    model_config = {"from_attributes": True}
