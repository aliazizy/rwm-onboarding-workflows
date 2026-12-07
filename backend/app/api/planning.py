"""Illustrative investment proposals during onboarding. No model or trading calls."""
from decimal import Decimal
from typing import Literal
from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field, ConfigDict, StrictInt, model_validator
from psycopg.types.json import Jsonb
from backend.app.auth.dependencies import TenantContext, require_tenant_context
from backend.app.api.cases import _raise_http_for_auth_error
from backend.app.intake.service import get_case_intake

router=APIRouter(prefix='/api/planning',tags=['planning'])

class Allocation(BaseModel):
    model_config=ConfigDict(extra='forbid')
    equities: Decimal=Field(ge=0,le=100,allow_inf_nan=False,max_digits=5,decimal_places=2)
    bonds: Decimal=Field(ge=0,le=100,allow_inf_nan=False,max_digits=5,decimal_places=2)
    cash: Decimal=Field(ge=0,le=100,allow_inf_nan=False,max_digits=5,decimal_places=2)
    alternatives: Decimal=Field(ge=0,le=100,allow_inf_nan=False,max_digits=5,decimal_places=2)

    @model_validator(mode='after')
    def total(self):
        if sum((self.equities,self.bonds,self.cash,self.alternatives))!=100:
            raise ValueError('Allocation must total 100%')
        return self

class InvestmentPlan(BaseModel):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=True)
    title: str=Field(min_length=1,max_length=180)
    goal: str=Field(min_length=1,max_length=2000)
    horizon_years: StrictInt=Field(ge=1,le=100)
    risk_profile: Literal['Conservative','Moderate','Growth','Aggressive']
    investment_amount: Decimal=Field(ge=1,le=1000000000,allow_inf_nan=False,max_digits=12,decimal_places=2)
    monthly_contribution: Decimal=Field(ge=0,le=1000000,allow_inf_nan=False,max_digits=9,decimal_places=2)
    liquidity_reserve: Decimal=Field(ge=0,le=1000000000,allow_inf_nan=False,max_digits=12,decimal_places=2)
    allocation: Allocation
    rationale: str=Field(min_length=1,max_length=4000)

class SaveProposal(BaseModel):
    proposal_id: str|None=Field(default=None,max_length=36)
    expected_revision: StrictInt=Field(ge=0)
    expected_case_revision: StrictInt=Field(ge=1)
    plan: InvestmentPlan

class PublishProposal(BaseModel):
    expected_revision: StrictInt=Field(ge=1)
    action: Literal['Share','Withdraw']
    reviewed: bool=False

@router.get('/{case_id}')
def planning_detail(case_id: str,response: Response,ctx: TenantContext=Depends(require_tenant_context)):
    response.headers['Cache-Control']='no-store'
    try:
        intake=get_case_intake(ctx.conn,case_id)
        facts=dict(ctx.conn.execute("""SELECT field_key,field_value FROM onboarding_responses
          WHERE case_id=%s AND step_key='investment_objectives' AND NOT is_invalidated_by_migration
          AND field_key IN ('risk_tolerance','investment_horizon_years','investment_objective','esg_preference')""",(case_id,)).fetchall())
        missing=[key for key in ['risk_tolerance','investment_horizon_years','investment_objective','esg_preference'] if facts.get(key) is None or facts.get(key)=='']
        return {'case_id':case_id,'case_revision':intake['revision'],'case_state':intake['state'],
                'intake_progress':intake['progress']['completion_percentage'],'facts':facts,'missing_fields':missing,
                'can_edit':_can_edit(ctx,case_id),
                'proposals':ctx.conn.execute('SELECT public.app_investment_proposals(%s)',(case_id,)).fetchone()[0]}
    except Exception as exc:_raise_http_for_auth_error(exc)


def _can_edit(ctx,case_id):
    # Public table reads are already tenant RLS scoped. Match the guarded SQL adviser rule.
    return bool(ctx.conn.execute("""SELECT 1 FROM onboarding_cases c
      JOIN service_engagements e ON e.tenant_id=c.tenant_id AND e.engagement_id=c.engagement_id
      JOIN staff_memberships m ON m.tenant_id=c.tenant_id AND m.user_id=%s
      WHERE c.tenant_id=%s AND c.case_id=%s AND m.is_active AND 'AdviserOperator'=ANY(m.roles)
      AND m.membership_id=COALESCE(e.assigned_adviser_id,c.assigned_operator_id) AND c.case_state NOT IN ('Rejected','Withdrawn','Closed')""",(ctx.user_id,ctx.tenant_id,case_id)).fetchone())

@router.post('/{case_id}')
def save_proposal(case_id: str,body: SaveProposal,response: Response,ctx: TenantContext=Depends(require_tenant_context)):
    response.headers['Cache-Control']='no-store'
    try:
        return ctx.conn.execute('SELECT public.cmd_save_investment_proposal(%s,%s,%s,%s,%s)',
            (case_id,body.proposal_id,body.expected_revision,body.expected_case_revision,Jsonb(body.plan.model_dump(mode='json')))).fetchone()[0]
    except Exception as exc:_raise_http_for_auth_error(exc)

@router.post('/{case_id}/{proposal_id}/actions')
def publish_proposal(case_id: str,proposal_id: str,body: PublishProposal,response: Response,ctx: TenantContext=Depends(require_tenant_context)):
    response.headers['Cache-Control']='no-store'
    try:
        return ctx.conn.execute('SELECT public.cmd_publish_investment_proposal(%s,%s,%s,%s,%s)',
            (case_id,proposal_id,body.expected_revision,body.action,body.reviewed)).fetchone()[0]
    except Exception as exc:_raise_http_for_auth_error(exc)
