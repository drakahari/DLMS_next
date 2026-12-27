"""Earned certification workspace and safe, manually selected AI context."""
from dataclasses import dataclass
from contextlib import contextmanager
from io import BytesIO
import json
import sqlite3
import uuid
from typing import Callable
from urllib.parse import urlencode
from flask import Blueprint, abort, current_app, make_response, redirect, render_template, request, send_file
from dlms.services import certifications as service
from dlms.services import certification_time as duration, certification_display
from decimal import Decimal
from dlms.prompts import DEFAULT_CERTIFICATION_PROMPT
from dlms.services.certification_presets import PRESETS, values as preset_values


@dataclass(frozen=True)
class CertificationDependencies:
    get_db: Callable
    load_config: Callable
    save_config: Callable
    lock: object
    render_lock: object


def create_certification_blueprint(deps):
    bp=Blueprint('certifications',__name__)

    @contextmanager
    def database(*, write=False):
        # Restore swaps the database under this same lock. Acquire it before
        # opening a connection so no request can commit to the replaced file.
        with deps.lock:
            conn=deps.get_db()
            try:
                # Record fields and their revision must come from one snapshot.
                if not write:conn.execute('BEGIN')
                yield conn
            finally:conn.close()

    def training_query(*, saved=False):
        # Both course editing and renewal must return to the same safe view.
        controls = certification_display.training_filters(request.args)
        if saved:
            controls = dict(saved=1, **controls)
        return '?' + urlencode(controls) if controls else ''

    def page(conn, mode, **values):
        cur=conn.cursor()
        cfg=deps.load_config()
        library_query = ''
        if mode in ('training', 'use_training') or (values.get('kind') == 'training' and values.get('record_id')):
            library_query = training_query()
        return render_template('certifications/workspace.html',page=mode,state=service.state(cur),
            library_query=library_query,
            ai_name={'chatgpt':'ChatGPT','claude':'Claude','gemini':'Gemini','local':'your configured AI'}.get(cfg.get('ai_provider','chatgpt'),'AI'),
            request_id=values.pop('request_id',uuid.uuid4().hex),records=service.collection(cur,cfg.get('certification_sort','earned')),
            duration_label=duration.label,duration_parts=duration.parts,certification_sort=cfg.get('certification_sort','earned'),
            presets=PRESETS,preset_values={k:preset_values(k) for k in PRESETS},**values)

    @bp.get('/certifications')
    def index():
        with database() as conn:return page(conn,'list')

    @bp.get('/certifications/new')
    @bp.get('/certifications/<cert_id>/edit')
    def certification_form(cert_id=None):
        with database() as conn:
            detail=service.detail(conn.cursor(),cert_id) if cert_id else None
            current=detail['cycles'][0] if detail and detail['cycles'] else None
            data={**detail['certification']['data'],**(current['data'] if current else {})} if detail else {}
            return page(conn,'form',kind='certification',record_id=cert_id,fields=data,parent=dict(cycle_id=current['id']) if current else {},edit_current=True)

    @bp.get('/certifications/<cert_id>/cycles/<cycle_id>/goal')
    @bp.get('/certifications/<cert_id>/cycles/<cycle_id>/requirements')
    def period_task(cert_id,cycle_id):
        with database() as conn:
            cycle=service.get(conn.cursor(),'certification_cycles',cycle_id)
            if cycle['certification_id']!=cert_id:abort(404)
            return page(conn,'form',kind='cycle',edit_scope=request.path.rsplit('/',1)[-1],
                record_id=cycle_id,fields=cycle['data'],task_period=cycle,parent=dict(certification_id=cert_id),
                certification=service.get(conn.cursor(),'certifications',cert_id))

    @bp.get('/certifications/<cert_id>')
    def detail(cert_id):
        with database() as conn:return page(conn,'detail',**service.detail(conn.cursor(),cert_id))

    @bp.get('/certifications/<cert_id>/cycles/new')
    @bp.get('/certifications/<cert_id>/cycles/<cycle_id>/edit')
    def cycle_form(cert_id,cycle_id=None):
        with database() as conn:
            cert=service.get(conn.cursor(),'certifications',cert_id)
            cycle=service.get(conn.cursor(),'certification_cycles',cycle_id) if cycle_id else None
            if cycle and cycle['certification_id']!=cert_id:abort(404)
            detail=service.detail(conn.cursor(),cert_id)
            return page(conn,'form',kind='cycle',record_id=cycle_id,fields=cycle['data'] if cycle else {},parent=dict(certification_id=cert_id,renewal_from=request.args.get('from',''),renewal_trigger=request.args.get('trigger','')),certification=cert,previous_period=detail['cycles'][0] if detail['cycles'] else None)

    @bp.get('/certifications/training')
    def training():
        with database() as conn:
            cur=conn.cursor();training_id=request.args.get('apply')
            if training_id:
                activity=service.get(cur,'certification_training',training_id)
                cycle_id=request.args.get('period')
                if cycle_id:
                    cycle=service.get(cur,'certification_cycles',cycle_id)
                    return redirect('/certifications/'+cycle['certification_id']+'/cycles/'+cycle_id+'/allocate?training='+training_id)
                return redirect('/certifications/training/'+training_id+'/renewals')
            activities=service.records(cur,'certification_training')
            uses={a['id']:[] for a in activities}
            for record in service.collection(cur):
                detail=service.detail(cur,record['id'])
                for period in detail['cycles']:
                    for allocation in period['allocations']:
                        uses[allocation['training_id']].append(dict(certification=record,period=period,allocation=allocation))
            library = certification_display.training_library(
                activities, query=request.args.get('q', ''), year=request.args.get('year', ''),
                order=request.args.get('sort', 'newest'))
            return page(conn, 'training', uses=uses, **library)

    @bp.route('/certifications/training/<training_id>/renewals',methods=['GET','POST'])
    def use_training(training_id):
        error=''
        if request.method=='POST':
            form=request.form
            try:
                ids=form.getlist('certifications')
                entries=[dict(certification_id=cid,cycle_id=form.get('period_'+cid),proposed=form.get('estimate_'+cid)) for cid in ids]
                payload=dict(action='use_training',training_id=training_id,entries=entries,request_id=form.get('request_id'),generation=form.get('generation'),revision=int(form.get('revision','-1')))
                with database(write=True) as conn:service.apply(conn,payload)
                return redirect('/certifications/training' + training_query(saved=True),code=303)
            except (ValueError,sqlite3.Error,OSError) as exc:
                error=(str(exc) if isinstance(exc,ValueError) else 'The save failed.')+' No renewal selections were saved. Retry the same form; if it is stale, reopen and compare your selections.'
        with database() as conn:
            cur=conn.cursor();activity=service.get(cur,'certification_training',training_id)
            options=[]
            for record in service.collection(cur):
                detail=service.detail(cur,record['id'])
                if not detail['cycles']:continue
                for period in detail['cycles']:
                    existing=next((a for a in period['allocations'] if a['training_id']==training_id),None)
                    period['existing']=existing
                    period['estimate']=existing['data'].get('proposed') if existing else duration.hours_projection(duration.number(duration.minutes(activity['data']))) if duration.hours_based(period['data']['unit']) else None
                options.append(detail)
            extra=dict(request_id=request.form.get('request_id'),retained_state=dict(generation=request.form.get('generation'),revision=request.form.get('revision'))) if error else {}
            return page(conn,'use_training',activity=activity,options=options,error=error,**extra),409 if error else 200

    @bp.get('/certifications/training/new')
    @bp.get('/certifications/training/<training_id>/edit')
    def training_form(training_id=None):
        with database() as conn:
            data=service.get(conn.cursor(),'certification_training',training_id)['data'] if training_id else {}
            return page(conn,'form',kind='training',record_id=training_id,fields=data,parent={})

    @bp.get('/certifications/<cert_id>/cycles/<cycle_id>/allocate')
    @bp.get('/certifications/<cert_id>/allocations/<allocation_id>/edit')
    def allocation_form(cert_id,cycle_id=None,allocation_id=None):
        with database() as conn:
            cur=conn.cursor(); row=service.get(cur,'certification_allocations',allocation_id) if allocation_id else None
            cycle_id=row['cycle_id'] if row else cycle_id
            cycle=service.get(cur,'certification_cycles',cycle_id)
            selected=service.get(cur,'certification_training',request.args['training']) if request.args.get('training') and not row else None
            detail=service.detail(cur,cert_id)
            if cycle['certification_id']!=cert_id:abort(404)
            return page(conn,'form',kind='allocation',record_id=allocation_id,fields=row['data'] if row else {},
                        training=service.records(cur,'certification_training'),parent=dict(certification_id=cert_id,cycle_id=cycle_id,training_id=row['training_id'] if row else selected['id'] if selected else ''),selected_training=service.get(cur,'certification_training',row['training_id']) if row else selected,selected_certification=detail['certification'],selected_period=cycle,is_current=detail['cycles'][0]['id']==cycle_id)

    def form_fields(form, *, parse_duration=True):
        fields={k[6:]:v for k,v in form.items() if k.startswith('field_')}
        if parse_duration and ('duration_hours' in form or 'duration_minutes' in form):
            total=duration.from_fields(form.get('duration_hours'),form.get('duration_minutes'))
            fields['duration_minutes']=total
            fields['hours']=duration.hours_projection(total)
        if form.get('tracking_present')=='yes':
            values={k[6:]:v for k,v in form.items() if k.startswith('track_')}
            values['requirement_known']=bool(fields.get('required','').strip())
            values['categories']=[dict(name=form.get(f'category_{i}_name',''),minimum=form.get(f'category_{i}_minimum',''),cap=form.get(f'category_{i}_cap','')) for i in range(6) if form.get(f'category_{i}_name','').strip()]
            fields['tracking']=values
        return fields

    @bp.route('/certifications/matches',methods=['GET','POST'])
    def matches():
        with database() as conn:
            cur=conn.cursor();cfg=deps.load_config();prompt='';error=''
            credentials=service.collection(cur);activities=service.records(cur,'certification_training')
            selected=request.form.getlist('credentials') if request.method=='POST' else [c['id'] for c in credentials if c['data']['non_expiring']!='yes' and c['data'].get('standing')!='superseded' and c['expiration']]
            if request.method=='POST':
                try:prompt=service.portfolio_prompt(cur,selected,request.form.getlist('training'),request.form.get('question',''),cfg.get('portfolio_ai_prompt_template'))
                except ValueError as exc:error=str(exc)
            url={'chatgpt':'https://chatgpt.com/','claude':'https://claude.ai/','gemini':'https://gemini.google.com/','local':cfg.get('ai_custom_url','')}.get(cfg.get('ai_provider','chatgpt'),'')
            return page(conn,'matches',training=activities,selected=selected,prompt=prompt,error=error,ai_url=url if cfg.get('ai_helper_enabled',True) else '')

    @bp.route('/certifications/<cert_id>/relationships',methods=['GET','POST'])
    def relationships(cert_id):
        error=''
        if request.method=='POST':
            form=request.form
            try:
                payload=dict(request_id=form.get('request_id'),generation=form.get('generation'),revision=int(form.get('revision','-1')),action='relationship',id=cert_id,
                    data={k:form.get(k,'') for k in ('target','trigger','rule','checked','conditions')},remove_relationship=form.get('remove')=='yes',confirm=form.get('confirm')=='yes')
                with database(write=True) as conn:service.apply(conn,payload)
                return redirect('/certifications/'+cert_id+'/relationships?saved=1',code=303)
            except (ValueError,sqlite3.Error,OSError) as exc:
                error=str(exc) if isinstance(exc,ValueError) else 'The relationship was not saved. Reopen and retry.'
        with database() as conn:
            extra=dict(request_id=request.form.get('request_id'),retained_state=dict(generation=request.form.get('generation'),revision=request.form.get('revision'))) if error else {}
            return page(conn,'relationships',certification=service.get(conn.cursor(),'certifications',cert_id),error=error,**extra),409 if error else 200

    @bp.post('/certifications/save')
    def save():
        form=request.form
        try:
            payload=dict(request_id=form.get('request_id'),generation=form.get('generation'),revision=int(form.get('revision','-1')),
                         action=form.get('kind'),id=form.get('record_id') or None,data=form_fields(form))
            if payload['action'] not in ('certification','cycle','training','allocation'):raise ValueError('Choose a supported certification form.')
            if form.get('edit_scope'):payload['edit_scope']=form['edit_scope']
            if form.get('edit_current')=='yes':payload['edit_current']=True
            if form.get('use_badge_certificate')=='yes':payload['use_badge_certificate']=True
            for key in ('certification_id','cycle_id','training_id','renewal_from','renewal_trigger'):
                if form.get(key):payload[key]=form[key]
            if form.get('confirm_relationship')=='yes':payload['confirm_relationship']=True
            if payload['action']=='training' and payload['id'] and form.get('confirm_training_impact')=='yes':
                payload['training_impact_confirmation']=form.get('training_impact_token','')
            if payload['action'] in ('cycle','allocation'):
                # Navigation requires this context after the commit. Reject a
                # malformed form before any write, including existing records.
                service.identifier(payload.get('certification_id'))
            for key in ('badge','certificate'):
                if form.get('remove_'+key)=='yes':payload['data'][key]=''
            uploads={k:f.stream.read(service.MAX_ATTACHMENT_BYTES+1) for k,f in request.files.items() if f.filename}
            with database(write=True) as conn:
                if payload['action'] in ('training','allocation') and payload['id'] and 'duration_minutes' in payload['data']:
                    table='certification_training' if payload['action']=='training' else 'certification_allocations'
                    old=service.get(conn.cursor(),table,payload['id'])['data']
                    if 'duration_minutes' not in old and duration.minutes(old)==Decimal(str(payload['data']['duration_minutes'])):
                        payload['data'].pop('duration_minutes');payload['data']['hours']=old['hours']
                result=service.apply(conn,payload,uploads,training_review_key=current_app.secret_key)
            kind=payload['action']
            if kind == 'training':
                if payload.get('id'):
                    return redirect('/certifications/training' + training_query(saved=True), code=303)
                url = '/certifications/training/' + result['id'] + '/renewals'
            else:
                url = '/certifications/' + (result['id'] if kind == 'certification' else payload['certification_id'])
            return redirect(url+'?saved=1',code=303)
        except service.TrainingEditReview as review:
            # A validation preview is a normal page; native shells must show
            # the same reviewed form instead of replacing it with an HTTP error.
            with database() as conn:
                return page(conn,'form',kind='training',record_id=form.get('record_id'),
                    fields=form_fields(form),parent={},training_edit_impact=review.impact,
                    training_impact_token=review.token,reselect_training_upload=review.reselect_upload,
                    request_id=form.get('request_id'),
                    retained_state=dict(generation=form.get('generation'),revision=form.get('revision')))
        except (ValueError,sqlite3.Error,OSError) as exc:
            with database() as conn:
                message=str(exc) if isinstance(exc,ValueError) else 'The save failed. No changes were applied. Retry with the same form; reselect any upload.'
                fields=form_fields(form,parse_duration=False)
                context={}
                if form.get('kind')=='cycle' and form.get('record_id'):
                    # Retain server-owned period context on errors without
                    # issuing a newer save guard or trusting posted provenance.
                    try:
                        saved=service.get(conn.cursor(),'certification_cycles',form['record_id'])
                        if saved['certification_id']==form.get('certification_id'):
                            context=dict(task_period=saved,certification=service.get(conn.cursor(),'certifications',saved['certification_id']))
                            # Provenance is server-owned and absent from submitted forms.
                            # Keep it visible on errors without advancing the save guards.
                            fields.pop('legacy_deadline',None)
                            if saved['data'].get('legacy_deadline'):
                                fields['legacy_deadline']=saved['data']['legacy_deadline']
                            if form.get('edit_scope')=='goal':
                                rules=dict(saved['data'].get('tracking',{}))
                                if 'required' in fields:rules['requirement_known']=bool(fields['required'].strip())
                                fields['tracking']=rules
                    except ValueError:pass
                return page(conn,'form',kind=form.get('kind'),edit_scope=form.get('edit_scope'),record_id=form.get('record_id'),fields=fields,**context,
                    parent={k:form.get(k,'') for k in ('certification_id','cycle_id','training_id','renewal_from','renewal_trigger')},
                    edit_current=form.get('edit_current')=='yes',use_badge_certificate=form.get('use_badge_certificate')=='yes',training=service.records(conn.cursor(),'certification_training'),error=message,request_id=form.get('request_id'),retained_state=dict(generation=form.get('generation'),revision=form.get('revision'))),409 if isinstance(exc,service.Conflict) else 400 if isinstance(exc,ValueError) else 503

    @bp.get('/certifications/remove/<table>/<record_id>')
    def confirm_delete(table,record_id):
        with database() as conn:return page(conn,'delete',record=service.get(conn.cursor(),table,record_id),table=table)

    @bp.post('/certifications/remove')
    def remove():
        f=request.form
        with database(write=True) as conn:
            try:
                service.apply(conn,dict(request_id=f.get('request_id'),generation=f.get('generation'),revision=int(f.get('revision','-1')),
                    action='delete',table=f.get('table'),id=f.get('record_id'),confirm=f.get('confirm')=='yes'))
            except (ValueError,sqlite3.Error) as exc:
                return page(conn,'error',error=str(exc) if isinstance(exc,ValueError) else 'Removal failed. Records were preserved.'),409
        return redirect('/certifications',code=303)

    @bp.get('/certifications/attachments/<attachment_id>/view')
    def view_attachment(attachment_id):
        from dlms.services.certificate_preview import IMAGE_TYPES, preview
        values = dict(attachment_id=attachment_id, downloadable=False)
        status = 200
        try:
            service.identifier(attachment_id)
            with database() as conn:
                row = conn.execute('SELECT * FROM certification_attachments WHERE id=?', (attachment_id,)).fetchone()
            if row is None:
                values['error'] = 'This certificate is missing. Reattach a verified copy through its edit form.'
                status = 404
            else:
                values['downloadable'] = row['mime'] in IMAGE_TYPES | {'application/pdf'}
                if not values['downloadable']:
                    values['error'] = 'This certificate type is unsupported. Use a PDF, PNG, JPEG or WebP document.'
                    status = 415
                else:
                    selected = request.args.get('page', '1')
                    if not selected.isascii() or not selected.isdecimal() or len(selected) > 4:
                        raise IndexError('Choose a valid certificate page number.')
                    values.update(preview(row['content'], row['mime'], row['sha256'], int(selected),
                                          render_lock=deps.render_lock))
        except IndexError as exc:
            values['error'], status = str(exc), 400
        except ValueError as exc:
            values['error'], status = str(exc), 400
        except Exception:
            # Never disclose native paths/parser diagnostics or claim a viewer opened.
            values['error'], status = 'The certificate preview could not be displayed. Download the original or reattach a verified copy.', 503
        response = make_response(render_template('certifications/view.html', **values), status)
        response.headers['Cache-Control'] = 'no-store'
        return response

    @bp.get('/certifications/attachments/<attachment_id>')
    def attachment(attachment_id):
        service.identifier(attachment_id)
        with database() as conn:
            row=conn.execute('SELECT * FROM certification_attachments WHERE id=?',(attachment_id,)).fetchone()
        if not row:return 'This attachment is missing. The certification and training records remain available.',404
        # Images can appear as badges; PDFs are download-only, never embedded.
        extension={'image/png':'.png','image/jpeg':'.jpg','image/webp':'.webp','application/pdf':'.pdf'}.get(row['mime'])
        if not extension:abort(415)
        response=send_file(BytesIO(row['content']),mimetype=row['mime'],as_attachment=row['mime']=='application/pdf',download_name='certification-evidence'+extension)
        response.headers['Cache-Control']='no-store'
        response.headers['Content-Security-Policy']="default-src 'none'; sandbox"
        return response

    @bp.post('/certifications/display')
    def display():
        try:
            count=certification_display.count(request.form['count']) if 'count' in request.form else None
            sort=certification_display.sort(request.form['sort']) if 'sort' in request.form else None
        except ValueError as exc:return str(exc),400
        with deps.lock:
            cfg=deps.load_config()
            if count is not None:cfg['certification_display_count']=count
            if sort is not None:cfg['certification_sort']=sort
            deps.save_config(cfg)
        return redirect('/certifications' if request.form.get('destination')=='list' else '/#myCertifications',code=303)

    @bp.route('/certifications/<cert_id>/ai',methods=['GET','POST'])
    def assistant(cert_id):
        with database() as conn:
            detail=service.detail(conn.cursor(),cert_id); cfg=deps.load_config(); prompt='';error=''
            cycle_id=request.values.get('cycle') or (detail['cycles'][0]['id'] if detail['cycles'] else '')
            cycle=next((c for c in detail['cycles'] if c['id']==cycle_id),None)
            if not cycle:abort(404)
            if request.method=='POST':
                try:
                    prompt=service.curated_prompt(conn.cursor(),cert_id,cycle_id,request.form.getlist('training'),request.form.get('question',''),
                        cfg.get('certification_ai_prompt_template'),include_certification='include_certification' in request.form,include_cycle='include_cycle' in request.form)
                except ValueError as exc:error=str(exc)
            # Matches the existing Law/Study Pack provider launcher, with no prompt in URL.
            url={'chatgpt':'https://chatgpt.com/','claude':'https://claude.ai/','gemini':'https://gemini.google.com/','local':cfg.get('ai_custom_url','')}.get(cfg.get('ai_provider','chatgpt'),'')
            return page(conn,'ai',**detail,cycle=cycle,prompt=prompt,error=error,ai_url=url if cfg.get('ai_helper_enabled',True) else '',question=request.form.get('question',''))

    @bp.errorhandler(ValueError)
    def invalid(exc):
        with database() as conn:return page(conn,'error',error=str(exc)),400

    @bp.errorhandler(sqlite3.Error)
    @bp.errorhandler(OSError)
    def unavailable(exc):
        return 'Certifications are temporarily unavailable. Existing records were not changed. Return to /certifications to retry.',503
    return bp
