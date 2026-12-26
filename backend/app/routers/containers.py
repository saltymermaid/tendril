"""Container CRUD router — per-user garden containers."""

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.database import get_db
from app.dependencies import get_current_user
from app.models.container import Container, SquareSupport
from app.models.planting import Planting
from app.models.variety import Variety
from app.models.user import User
from app.models.yard import YardObject
from app.schemas.container import (
    ContainerCreate,
    ContainerDetailResponse,
    ContainerListResponse,
    ContainerUpdate,
    SquareSupportCreate,
    SquareSupportResponse,
)

router = APIRouter(prefix="/api/containers", tags=["containers"])


@router.get("/overview")
async def containers_overview(
    as_of: date | None = Query(None, alias="date", description="View plantings active on this date"),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Return all containers with their plantings for the overview page."""
    view_date = as_of or date.today()

    # Get all containers
    stmt = (
        select(Container)
        .options(selectinload(Container.square_supports))
        .where(Container.user_id == user.id)
        .order_by(Container.name)
    )
    result = await db.execute(stmt)
    containers = result.scalars().all()

    # Get all plantings active on the view date
    planting_stmt = (
        select(Planting)
        .options(
            selectinload(Planting.variety).selectinload(Variety.category),
        )
        .where(
            Planting.user_id == user.id,
            Planting.in_ground_on(view_date),
        )
    )
    planting_result = await db.execute(planting_stmt)
    all_plantings = planting_result.scalars().all()

    # Count planned (not yet in the ground) plantings per container, including
    # ones scheduled after the view date — those aren't in all_plantings.
    planned_result = await db.execute(
        select(Planting.container_id, func.count())
        .where(
            Planting.user_id == user.id,
            Planting.status == "not_started",
            Planting.end_date > view_date,
        )
        .group_by(Planting.container_id)
    )
    planned_by_container = dict(planned_result.all())

    # Group plantings by container
    plantings_by_container: dict[int, list] = {}
    for p in all_plantings:
        plantings_by_container.setdefault(p.container_id, []).append(p)

    # Build response
    overview = []
    for c in containers:
        container_plantings = plantings_by_container.get(c.id, [])

        # Calculate total slots
        if c.type == "grid_bed":
            total_slots = (c.width or 0) * (c.height or 0)
        else:
            total_slots = (c.levels or 0) * (c.pockets_per_level or 0)

        # Count planted slots (unique squares occupied)
        planted_slots = set()
        for p in container_plantings:
            if c.type == "grid_bed":
                for dx in range(p.square_width):
                    for dy in range(p.square_height):
                        planted_slots.add((p.square_x + dx, p.square_y + dy))
            else:
                planted_slots.add((p.tower_level, p.square_x))

        compact_plantings = []
        for p in container_plantings:
            variety = p.variety
            category = variety.category if variety else None
            compact_plantings.append({
                "id": p.id,
                "square_x": p.square_x,
                "square_y": p.square_y,
                "square_width": p.square_width,
                "square_height": p.square_height,
                "tower_level": p.tower_level,
                "is_companion": p.is_companion,
                "status": p.status,
                "variety_name": variety.name if variety else None,
                "category_name": category.name if category else None,
                "category_color": category.color if category else None,
            })

        overview.append({
            "id": c.id,
            "name": c.name,
            "type": c.type,
            "location_description": c.location_description,
            "width": c.width,
            "height": c.height,
            "levels": c.levels,
            "pockets_per_level": c.pockets_per_level,
            "total_slots": total_slots,
            "planted_slots": len(planted_slots),
            "growing_count": sum(1 for p in container_plantings if p.status == "in_progress"),
            "planned_count": planned_by_container.get(c.id, 0),
            "plantings": compact_plantings,
        })

    return overview


@router.get("", response_model=list[ContainerListResponse])
async def list_containers(
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """List all containers for the current user."""
    stmt = (
        select(Container)
        .where(Container.user_id == user.id)
        .order_by(Container.name)
    )
    result = await db.execute(stmt)
    containers = result.scalars().all()

    placed_result = await db.execute(
        select(YardObject.container_id).where(YardObject.container_id.isnot(None))
    )
    placed_ids = {row[0] for row in placed_result.all()}

    return [
        ContainerListResponse.model_validate(c, from_attributes=True).model_copy(
            update={"is_placed": c.id in placed_ids}
        )
        for c in containers
    ]


@router.get("/{container_id}", response_model=ContainerDetailResponse)
async def get_container(
    container_id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Get container detail with support structures."""
    stmt = (
        select(Container)
        .options(selectinload(Container.square_supports))
        .where(Container.id == container_id, Container.user_id == user.id)
    )
    result = await db.execute(stmt)
    container = result.scalar_one_or_none()

    if not container:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Container not found",
        )

    yard_result = await db.execute(
        select(YardObject.yard_id).where(YardObject.container_id == container_id)
    )
    yard_id = yard_result.scalar_one_or_none()

    return ContainerDetailResponse.model_validate(container, from_attributes=True).model_copy(
        update={"yard_id": yard_id}
    )


@router.post("", response_model=ContainerDetailResponse, status_code=status.HTTP_201_CREATED)
async def create_container(
    data: ContainerCreate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Create a new container."""
    # Validate type-specific fields
    if data.type == "grid_bed":
        if not data.width or not data.height:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Grid beds require width and height",
            )
    elif data.type == "tower":
        if not data.levels or not data.pockets_per_level:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Towers require levels and pockets_per_level",
            )
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Container type must be 'grid_bed' or 'tower'",
        )

    container = Container(user_id=user.id, **data.model_dump())
    db.add(container)
    await db.commit()
    await db.refresh(container)

    return await get_container(container.id, db, user)


@router.put("/{container_id}", response_model=ContainerDetailResponse)
async def update_container(
    container_id: int,
    data: ContainerUpdate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Update a container."""
    stmt = (
        select(Container)
        .where(Container.id == container_id, Container.user_id == user.id)
    )
    result = await db.execute(stmt)
    container = result.scalar_one_or_none()

    if not container:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Container not found",
        )

    update_data = data.model_dump(exclude_unset=True)
    for field, value in update_data.items():
        setattr(container, field, value)

    await db.commit()
    return await get_container(container_id, db, user)


@router.delete("/{container_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_container(
    container_id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Delete a container (only if no active plantings)."""
    stmt = (
        select(Container)
        .where(Container.id == container_id, Container.user_id == user.id)
    )
    result = await db.execute(stmt)
    container = result.scalar_one_or_none()

    if not container:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Container not found",
        )

    # Check for active plantings
    active = await db.execute(
        select(Planting.id)
        .where(
            Planting.container_id == container_id,
            Planting.status.notin_(["removed", "finished"]),
        )
        .limit(1)
    )
    if active.scalar_one_or_none() is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cannot delete container with active plantings",
        )

    await db.delete(container)
    await db.commit()


@router.put(
    "/{container_id}/squares/{x}/{y}/support",
    response_model=SquareSupportResponse,
)
async def set_square_support(
    container_id: int,
    x: int,
    y: int,
    data: SquareSupportCreate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Set or update support structure on a grid square."""
    # Verify container exists and is a grid bed
    stmt = (
        select(Container)
        .where(Container.id == container_id, Container.user_id == user.id)
    )
    result = await db.execute(stmt)
    container = result.scalar_one_or_none()

    if not container:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Container not found",
        )

    if container.type != "grid_bed":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Support structures are only for grid beds",
        )

    # Validate coordinates
    if x < 0 or x >= (container.width or 0) or y < 0 or y >= (container.height or 0):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Coordinates ({x}, {y}) out of bounds for {container.width}x{container.height} grid",
        )

    # Upsert support
    existing = await db.execute(
        select(SquareSupport).where(
            SquareSupport.container_id == container_id,
            SquareSupport.square_x == x,
            SquareSupport.square_y == y,
        )
    )
    support = existing.scalar_one_or_none()

    if support:
        support.support_type = data.support_type
    else:
        support = SquareSupport(
            container_id=container_id,
            square_x=x,
            square_y=y,
            support_type=data.support_type,
        )
        db.add(support)

    await db.commit()
    await db.refresh(support)
    return support


@router.delete(
    "/{container_id}/squares/{x}/{y}/support",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def remove_square_support(
    container_id: int,
    x: int,
    y: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Remove support structure from a grid square."""
    # Verify container ownership
    stmt = (
        select(Container)
        .where(Container.id == container_id, Container.user_id == user.id)
    )
    result = await db.execute(stmt)
    container = result.scalar_one_or_none()

    if not container:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Container not found",
        )

    existing = await db.execute(
        select(SquareSupport).where(
            SquareSupport.container_id == container_id,
            SquareSupport.square_x == x,
            SquareSupport.square_y == y,
        )
    )
    support = existing.scalar_one_or_none()

    if support:
        await db.delete(support)
        await db.commit()
