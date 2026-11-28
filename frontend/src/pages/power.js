import {el} from '../dom.js';
import {studio} from '../booth-api.js';
import {booths,desk,tickets} from '../booth-state.js';
import {input,mayWrite,percent,submit} from '../inputs.js';
import {status,titleBlock} from '../widgets.js';
import {showPicker} from '../components/show-picker.js';
import {tag} from '../components/status-tag.js';

export async function power(root,role) {
  const venue=el('section',{class:'ledger'});
  const actions=el('section',{class:'action'});
  const lineup=el('div',{class:'strip'});
  const board=el('section',{class:'ledger'});
  async function load() {
    const data=await studio.board();
    lineup.replaceChildren(showPicker(data.booths,draw));
    draw(desk.booth);
    drawTickets(data.tickets);
    function draw(code) {
      const booth=data.booths.find(row=>row.code===code);
      const history=data.receipts.filter(row=>row.booth_code===code).sort((a,b)=>b.revision-a.revision);
      venue.replaceChildren(el('h2',{},booth.venue),el('p',{class:'clock'},booth.show_slot),
        el('p',{},booth.projector+' · '+booth.mount+' 卡口 · '+booth.title_card),
        tag(booths,booth.state),el('h3',{},'电气签收'),
        history.length ? history.map(row=>el('div',{class:'stationrow'},
          el('div',{},el('p',{class:'mono'},row.code+' / '+row.circuit),
            el('p',{},row.voltage+' V · '+(row.earth?'接地确认':'未接地')+' · 跳闸 '+row.breakers+' 次')),
          el('div',{},row.valid?'验收合格':'拒绝接电'),
          role==='reviewer' ? submit('fix-'+row.code,[input('circuit','改正箱号',{value:row.circuit})],
            '改正箱号',async form=>{
              const result=await studio.recircuit(row.code,{circuit:form.get('circuit')});
              await load();
              venue.prepend(status(summarize(result),'ok'));
            }) : null)) : status('此场地尚未验收。'));
      actions.replaceChildren(el('h2',{},'实际测电回执'));
      if (!mayWrite(role) || booth.state==='cleared') {
        actions.append(status('此放映位当前不可写入电气回执。'));
        return;
      }
      actions.append(submit('outlet',[input('circuit','配电箱回路',{value:'BOX-03'}),
        input('voltage','线电压（V）',{type:'number',step:'.1',value:'220'}),
        input('breakers','试运行跳闸次数',{type:'number',min:'0',max:'100',value:'0'}),
        el('label',{},el('input',{type:'checkbox',name:'earth'}),' 接地确认')],
        '签电气回执',async form=>{
          const result=await studio.outlet(booth.code,{circuit:form.get('circuit'),voltage:Number(form.get('voltage')),
            breakers:Number(form.get('breakers')),earth:form.has('earth')});
          await load();
          actions.prepend(status(result.receipt.valid?'插座验收通过，允许跑校准卡。':'接电条件不足，已留拒绝回执。','ok'));
        }));
    }
  }
  function drawTickets(list) {
    board.replaceChildren(el('h2',{},'配电箱排查单'),
      el('p',{class:'intro'},'同一配电箱下两台放映机十分钟内签入的检测都判闪变、把握都过八成，即自动开单；同箱未结单只补记证据。'));
    if (!list.length) {
      board.append(status('当前没有排查单。'));
      return;
    }
    for (const row of list) board.append(ticketCard(row));
  }
  function ticketCard(row) {
    const people=['开单 '+row.opened_by];
    if (row.claimed_by) people.push('领单 '+row.claimed_by);
    if (row.closed_by) people.push('结单 '+row.closed_by+(row.note?' · '+row.note:''));
    if (row.revoked_by) people.push('撤单 '+row.revoked_by+' · '+row.revoke_reason);
    const card=el('div',{class:'stationrow'},
      el('div',{},el('p',{class:'mono'},row.code+' / '+row.circuit),
        row.evidence.map(item=>el('p',{},item.measurement+' · '+item.booth_code+' · 把握 '+percent(item.probability)+
          (item.circuit && item.circuit!==row.circuit ? ' · 现归 '+item.circuit : ''))),
        el('p',{class:'clock'},people.join(' · '))),
      el('div',{},tag(tickets,row.state)));
    if (mayWrite(role) && row.state==='open') {
      card.append(el('button',{type:'button',onclick:async event=>{
        event.target.disabled=true;
        try {
          await studio.claim(row.code);
          await load();
        } catch(error) {
          board.prepend(status(error.message,'error'));
        }
      }},'领单'));
    }
    if (mayWrite(role) && row.state==='claimed') {
      card.append(submit('close-'+row.code,[input('note','结单结论',{required:undefined,maxlength:'160',
        placeholder:'检修结论，可留空'})],'结单',async form=>{
        await studio.closeTicket(row.code,{note:form.get('note')||null});
        await load();
      }));
    }
    return card;
  }
  function summarize(result) {
    const moves=[];
    for (const out of result.outcomes) {
      if (out.opened) moves.push('补开 '+out.opened);
      if (out.revoked) moves.push('撤单 '+out.revoked);
      if (!out.opened && out.appended.length) moves.push(out.circuit+' 补记证据 '+out.appended.join('、'));
    }
    return moves.length ? '箱号已改正：'+moves.join('；')+'。' : '箱号已改正，两箱暂无新变化。';
  }
  root.replaceChildren(titleBlock('巡回放映 / 电气', '放映点插座验收','每个场次留独立配电回执。接地、电压和试运行跳闸条件必须同时合格。'),
    lineup,el('div',{class:'spread'},venue,actions),board);
  await load();
}
