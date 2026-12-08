from fastapi import APIRouter, Query

router = APIRouter(prefix='/timeline', tags=['timeline'])

@router.get('/day')
async def get_timeline_day(
    day: str = Query(...),
    user_email: str = Query(''),
) -> dict:
    return {
        'day': day,
        'user_email': user_email,
        'workouts': [],
        'meals': [],
        'observations': [],
        'checkins': [],
    }
