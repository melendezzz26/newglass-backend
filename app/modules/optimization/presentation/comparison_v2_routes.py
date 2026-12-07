"""Explicit comparison-v2 HTTP surface with versioned manual confirmation."""
import asyncio
import json
import time
from typing import Annotated, Literal
from pydantic import Field

from fastapi import APIRouter, Depends, Header, HTTPException, Path, Query, Request, Response
from starlette.concurrency import run_in_threadpool
from app.modules.authentication.presentation.dependencies import get_database_session

from ..application.errors import RunError
from ..application.comparison_confirmation import ConfirmComparisonV2
from ..application.visual import MAX_RESPONSE_BYTES, mask_window
from .admission_gate import ADMISSION_CLOSED_DETAIL
from .comparison_routes import ObservationResponse
from .comparison_supervision_v2 import get_comparison_v2_coordinator
from .comparison_v2_schemas import ComparisonSummaryV2, ExecutionResponseV2, ComparisonReleaseV2, ComparisonMaskPayloadV2, PositiveIdV2
from .comparison_v2_schemas import ComparisonSelectionV2, ComparisonConfirmationV2
from .comparison_v2_schemas import ComparisonHistoryV2, ComparisonCancelV2, ComparisonCancelResponseV2
from .confirmation_serialization import confirmation_response
from .comparison_v2_serialization import comparison_response_v2, execution_response_v2
from .run_auth import run_permission
from .run_routes import RunRoute, visual_response
from .run_schemas import ContractV1, RunRequestV1
from .progress import Cursor, PageSize, ProgressPage, admit_progress_reader, read_progress
from .visual_serialization import describe_record

Id=Annotated[int,Path(gt=0,le=2147483647)]
Key=Annotated[str,Header(alias='Idempotency-Key',min_length=8,max_length=64,pattern=r'^[A-Za-z0-9_-]+$')]
router=APIRouter(prefix='/comparisons-v2',route_class=RunRoute)


class ComparisonRequestV2(RunRequestV1):
    order_ids: Annotated[list[PositiveIdV2],Field(min_length=1)]


class ComparisonQueueStatusV2(ContractV1):
    comparison_id: PositiveIdV2
    version: PositiveIdV2
    state: Literal['WAITING', 'RUNNING', 'TERMINAL', 'RECOVERY_BLOCKED']


def get_comparison_v2_uow(coordinator=Depends(get_comparison_v2_coordinator)):
    return coordinator.uow


def load(identifier,actor_id,uow,coordinator,*,response=None,allow_blocked=False):
    with uow() as tx: current=tx.comparisons_v2.get_owned(identifier,actor_id)
    if not current.terminal and not current.waiting:
        proven=coordinator.reconcile(identifier)
        with uow() as tx: current=tx.comparisons_v2.get_owned(identifier,actor_id)
        if not proven and not current.terminal:
            if allow_blocked:
                response.headers['X-Comparison-Recovery']='BLOCKED'
            else:
                raise RunError('RECOVERY_BLOCKED','No se puede acreditar el cierre seguro; el trabajo sigue bloqueado.',
                    details={'comparison_id':identifier})
    return current


def execution_in(current,identifier):
    execution=next((e for e in current.executions if e.execution_id==identifier),None)
    if execution is None: raise RunError('NOT_FOUND','La ejecución no pertenece a esta comparación.')
    return execution


def load_visual_owner(identifier, actor_id, uow, coordinator, execution_id=None, *, allow_waiting=False):
    with uow() as tx:
        terminal = tx.comparisons_v2.visual_scope_owned(identifier, actor_id, execution_id)
        if not terminal and tx.comparisons_v2.has_waiting(identifier):
            if allow_waiting:
                return False
            raise RunError('VISUAL_DATA_UNAVAILABLE', 'La comparación aún está en espera.')
    if not terminal and not coordinator.reconcile(identifier):
        raise RunError('RECOVERY_BLOCKED', 'No se puede acreditar el cierre seguro; el trabajo sigue bloqueado.',
            details={'comparison_id':identifier})
    return True


def retained_job(coordinator,identifier):
    if getattr(coordinator, "external_worker", False):
        raise RunError('VISUAL_DATA_UNAVAILABLE', 'El avance visual no está disponible entre procesos. Consulta los resultados persistidos.')
    with coordinator.lock:
        job=coordinator.job
        if (job is not None and job.comparison.comparison_id==identifier and hasattr(job,'sequence')
            and job.finished_at is not None and time.monotonic()-job.finished_at>=job.store.ttl
            and job.closed.is_set()):
            job.dispose()
        if (job is None or job.comparison.comparison_id!=identifier or not hasattr(job,'sequence')
            or job.disposed or job.finished_at is not None and time.monotonic()-job.finished_at>=job.store.ttl):
            raise RunError('VISUAL_DATA_UNAVAILABLE','El avance visual expiró. Recupera los resultados persistidos.')
        return job


@router.post('',status_code=201,response_model=ComparisonSummaryV2)
def start(request:ComparisonRequestV2,http_request:Request,response:Response,key:Key,
          user=Depends(run_permission('optimization.execute')),
          uow=Depends(get_comparison_v2_uow),coordinator=Depends(get_comparison_v2_coordinator)):
    permitted = getattr(http_request.state, 'optimization_acceptance_orders', None)
    if permitted is not None and not permitted.issuperset(request.order_ids):
        raise HTTPException(503, ADMISSION_CLOSED_DETAIL, headers={'Cache-Control': 'no-store'})
    accepted=coordinator.start(request.order_ids,user.user_id,key)
    # An ambiguous recovered request must not masquerade as a successful new start.
    current=load(accepted.comparison_id,user.user_id,uow,coordinator)
    response.headers['Location']=f'/api/optimization/comparisons-v2/{current.comparison_id}'
    return comparison_response_v2(current)


@router.get('/requests/{key}',response_model=ComparisonSummaryV2)
def request_status(key:Annotated[str,Path(min_length=8,max_length=64,pattern=r'^[A-Za-z0-9_-]+$')],
                   user=Depends(run_permission('optimization.view')),
                   uow=Depends(get_comparison_v2_uow),coordinator=Depends(get_comparison_v2_coordinator)):
    with uow() as tx: current=tx.comparisons_v2.find_by_key(user.user_id,key,lock=False)
    if current is None: raise RunError('NOT_FOUND','No se encontró la solicitud comparativa.')
    return comparison_response_v2(load(current.comparison_id,user.user_id,uow,coordinator))


@router.get('/history', response_model=ComparisonHistoryV2)
def history(before_id: Annotated[int | None, Query(gt=0, le=2147483647)] = None,
            limit: Annotated[int, Query(ge=1, le=20)] = 20,
            user=Depends(run_permission('optimization.view')), uow=Depends(get_comparison_v2_uow)):
    with uow() as tx:
        return tx.comparisons_v2.history_owned(user.user_id, before_id=before_id, limit=limit)


@router.get('/{comparison_id}',response_model=ComparisonSummaryV2)
def get_comparison(comparison_id:Id,response:Response,user=Depends(run_permission('optimization.view')),
                   uow=Depends(get_comparison_v2_uow),coordinator=Depends(get_comparison_v2_coordinator)):
    return comparison_response_v2(load(comparison_id,user.user_id,uow,coordinator,response=response,
        allow_blocked=getattr(coordinator, "external_worker", False) is True))


@router.get('/{comparison_id}/queue', response_model=ComparisonQueueStatusV2)
def get_queue_status(comparison_id: Id, response: Response, user=Depends(run_permission('optimization.view')),
                     uow=Depends(get_comparison_v2_uow), coordinator=Depends(get_comparison_v2_coordinator)):
    current = load(comparison_id, user.user_id, uow, coordinator, response=response, allow_blocked=True)
    if current.terminal:
        state = 'TERMINAL'
    elif current.waiting:
        state = 'WAITING'
    elif response.headers.get('X-Comparison-Recovery') == 'BLOCKED':
        state = 'RECOVERY_BLOCKED'
    else:
        state = 'RUNNING'
    return ComparisonQueueStatusV2(comparison_id=comparison_id, version=current.version, state=state)


@router.get('/{comparison_id}/executions/{execution_id}',response_model=ExecutionResponseV2)
def get_execution(comparison_id:Id,execution_id:Id,response:Response,
                  user=Depends(run_permission('optimization.view')),
                  uow=Depends(get_comparison_v2_uow),coordinator=Depends(get_comparison_v2_coordinator)):
    current=load(comparison_id,user.user_id,uow,coordinator,response=response,allow_blocked=True)
    return execution_response_v2(current,execution_in(current,execution_id))


@router.get('/{comparison_id}/progress', response_model=ProgressPage,
            dependencies=[Depends(admit_progress_reader, scope="function")])
def comparison_progress(comparison_id: Id, response: Response, after_sequence: Cursor = None, limit: PageSize = 16,
        user=Depends(run_permission('optimization.view')), db=Depends(get_database_session, scope="function")):
    return read_progress(db, comparison_id, user.user_id, profile="V2", after_sequence=after_sequence,
                         limit=limit, response=response)


@router.put('/{comparison_id}/selection', response_model=ComparisonSummaryV2)
def select_execution(comparison_id: Id, request: ComparisonSelectionV2,
                     user=Depends(run_permission('optimization.execute')),
                     uow=Depends(get_comparison_v2_uow), coordinator=Depends(get_comparison_v2_coordinator)):
    load(comparison_id, user.user_id, uow, coordinator)
    with uow() as tx:
        current = tx.comparisons_v2.select(comparison_id, request.execution_id, request.expected_version, user.user_id)
    return comparison_response_v2(current)


@router.post('/{comparison_id}/confirm', response_model=ComparisonConfirmationV2)
def confirm(comparison_id: Id, request: ComparisonSelectionV2, key: Key,
            user=Depends(run_permission('optimization.confirm')),
            uow=Depends(get_comparison_v2_uow), coordinator=Depends(get_comparison_v2_coordinator)):
    load(comparison_id, user.user_id, uow, coordinator)
    receipt = ConfirmComparisonV2(uow).execute(comparison_id, request.execution_id, request.expected_version, key, user.user_id)
    with uow() as tx:
        current = tx.comparisons_v2.get_owned(comparison_id, user.user_id)
    return ComparisonConfirmationV2(comparison_id=comparison_id, execution_id=request.execution_id,
        version=current.version, receipt=confirmation_response(receipt))


def open_events(comparison_id, actor_id, after_sequence, uow, coordinator):
    if not load_visual_owner(comparison_id, actor_id, uow, coordinator, allow_waiting=True):
        return None
    job=retained_job(coordinator,comparison_id)
    job.check_cursor(after_sequence)
    observer=job.observe()
    return ObservationResponse(job.lines(after_sequence,observer),observer)


@router.get('/{comparison_id}/events')
async def events(comparison_id: Id, after_sequence: Annotated[int, Query(ge=0)] = 0,
                 user=Depends(run_permission('optimization.view')),
                 uow=Depends(get_comparison_v2_uow), coordinator=Depends(get_comparison_v2_coordinator)):
    # Existing clients may subscribe as soon as POST returns, before the first dispatch tick.
    if getattr(coordinator, "external_worker", False) is True:
        await run_in_threadpool(load_visual_owner, comparison_id, user.user_id, uow, coordinator)
        retained_job(coordinator, comparison_id)
    for attempt in range(4):
        observation = await run_in_threadpool(open_events, comparison_id, user.user_id, after_sequence, uow, coordinator)
        if observation is not None:
            return observation
        if attempt < 3:
            await asyncio.sleep(.25)
    raise RunError('VISUAL_DATA_UNAVAILABLE', 'La comparación aún está en espera.')


@router.get('/{comparison_id}/executions/{execution_id}/visual')
def manifest(comparison_id:Id,execution_id:Id,offset:Annotated[int,Query(ge=0,le=1024)]=0,
             user=Depends(run_permission('optimization.view')),
             uow=Depends(get_comparison_v2_uow),coordinator=Depends(get_comparison_v2_coordinator)):
    load_visual_owner(comparison_id,user.user_id,uow,coordinator,execution_id)
    data=json.dumps(retained_job(coordinator,comparison_id).manifest(execution_id,offset),
        separators=(',',':'),allow_nan=False)
    if len(data.encode())>MAX_RESPONSE_BYTES: raise RunError('INTERNAL_ERROR','El manifiesto excede su presupuesto.')
    return Response(data,media_type='application/json')


@router.get('/{comparison_id}/executions/{execution_id}/visual/masks/{mask_ref}')
def mask(comparison_id:Id,execution_id:Id,mask_ref:Annotated[str,Path(pattern=r'^[a-f0-9]{32}$')],
         row_start:Annotated[int,Query(ge=0)]=0,column_start:Annotated[int,Query(ge=0)]=0,
         row_count:Annotated[int|None,Query(gt=0,le=256)]=None,column_count:Annotated[int|None,Query(gt=0,le=1024)]=None,
         user=Depends(run_permission('optimization.view')),
         uow=Depends(get_comparison_v2_uow),coordinator=Depends(get_comparison_v2_coordinator)):
    load_visual_owner(comparison_id,user.user_id,uow,coordinator,execution_id)
    with uow() as tx: tx.comparisons_v2.get_visual_reference(comparison_id,execution_id,mask_ref)
    job=retained_job(coordinator,comparison_id)
    with job.condition:
        method,session=job.session(execution_id)
        record=session.get(mask_ref)
        data=mask_window(record,row_start=row_start,column_start=column_start,row_count=row_count,column_count=column_count)
        spans=data.pop('spans_by_row')
        return visual_response(ComparisonMaskPayloadV2(**job.descriptor(method,describe_record(session,record)),
            geometria_original=dict(record.owner.geometry),geometria=dict(record.orientation.geometry),
            window=data,spans_by_row=spans))


def cancel_response(current):
    state = current.cancellation["status"] if current.cancellation else "NONE"
    return ComparisonCancelResponseV2(comparison_id=current.comparison_id, version=current.version,
        cancel_state=state, terminal=current.terminal, supervisor_stopped=current.supervisor_stopped)


@router.post('/{comparison_id}/cancel',response_model=ComparisonCancelResponseV2)
def request_cancel(comparison_id:Id, request:ComparisonCancelV2, response:Response, key:Key,
                   user=Depends(run_permission('optimization.execute')),
                   coordinator=Depends(get_comparison_v2_coordinator)):
    current = coordinator.request_cancel(comparison_id,user.user_id,key,request.expected_version)
    response.status_code = 200 if current.terminal else 202
    return cancel_response(current)


@router.get('/{comparison_id}/cancel',response_model=ComparisonCancelResponseV2)
def cancellation_status(comparison_id:Id, response:Response,
                        user=Depends(run_permission('optimization.view')),
                        uow=Depends(get_comparison_v2_uow),
                        coordinator=Depends(get_comparison_v2_coordinator)):
    current = load(comparison_id,user.user_id,uow,coordinator,response=response,allow_blocked=True)
    return cancel_response(current)


@router.post('/{comparison_id}/release',response_model=ComparisonSummaryV2)
def release(comparison_id:Id,request:ComparisonReleaseV2,user=Depends(run_permission('optimization.execute')),
            uow=Depends(get_comparison_v2_uow),coordinator=Depends(get_comparison_v2_coordinator)):
    load(comparison_id,user.user_id,uow,coordinator)
    with uow() as tx: current=tx.comparisons_v2.release(comparison_id,user.user_id,request.expected_version)
    return comparison_response_v2(current)
