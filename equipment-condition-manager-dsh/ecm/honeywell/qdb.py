"""Normalize the fixed, SELECT-only QDB evidence export; no database engine here."""
import re


def normalize_selection(export, source_file):
    if (export.get('method') != 'INSTALLED_ACCESS_ODBC_READONLY_SELECT_ALLOWLIST' or
        export.get('stored_queries_executed') is not False or export.get('network_access') is not False or
        export.get('sha256_before') != export.get('sha256_after') or
        not re.fullmatch('[0-9a-fA-F]{64}', export.get('sha256_before',''))):
        raise ValueError('QDB 只读来源证据无效')
    tables=export['tables']
    items={r['ItemID']:r for r in tables['items']}
    classes={r['Mask']:r for r in tables['classes']}
    if len(items) != len(tables['items']) or len(classes) != len(tables['classes']):
        raise ValueError('QDB 记录身份重复')
    digest=export['sha256_before'].lower()
    def proof(table, identifier):
        return [{'file':source_file,'sha256':digest,'method':'INSTALLED_ODBC_READONLY_SELECT',
                 'table':table,'record_key':{'ParentID':identifier},'byte_offset':None,
                 'byte_offset_status':'UNAVAILABLE_ODBC_ROW_LOCATOR',
                 'join':'tblItems.ItemID = '+table+'.ParentID',
                 'item_record_key':{'ItemID':identifier},
                 'query_reference':'engineering-select.json#/queries/'+('points' if table=='tbl00000' else 'controllers')}]
    definitions,controllers=[],[]
    for key,table,class_name in [('controllers','tbl00002','EXCEL5000PointController'),('points','tbl00000','EXCEL5000PointPoint')]:
        seen=set()
        for row in tables[key]:
            identifier=row['ParentID']
            if identifier in seen or identifier not in items:
                raise ValueError('QDB 主从表关联重复或缺失')
            seen.add(identifier)
            item=items[identifier]
            if item['TagDeleted'] is not False:
                raise ValueError('删除标记存在或未知，需人工核对')
            if classes.get(item['Mask'],{}).get('Class') != class_name:
                raise ValueError('类掩码与实际字段表不一致')
            raw={k:v for k,v in row.items() if k.startswith(class_name)}
            # A whitelist of extracted engineering fields, never scripts/credentials.
            if any(re.search('script|password|secret|credential|license',k,re.I) for k in raw):
                raise ValueError('点表证据包含非白名单敏感字段')
            result={'native_id':str(identifier),'name':item['ItemName'],
                    'business_name_raw':item['ItemDescription'],'class_name':class_name,
                    'class_version_raw':classes[item['Mask']]['Version'],
                    'raw_fields':raw,'evidence':proof(table,identifier)}
            if key=='controllers':
                result.update(configuration_id=row[class_name+'ControllerID'],
                    cbus_number=row[class_name+'CbusNumber'],point_server_alias=row[class_name+'PointServerAlias'])
                controllers.append(result)
            else:
                result.update(user_address=row[class_name+'UserAddress'],controller_ref=row[class_name+'ControllerID'],
                    item_type=row[class_name+'Excel5000ItemType'],unit=None,scaling=None,
                    communication_address_status='UNVERIFIED')
                definitions.append(result)
    names={r['name'] for r in controllers}
    if len(names)!=len(controllers):
        raise ValueError('控制器名称不唯一，禁止自动关联')
    for row in definitions:
        row['controller_link_status']='CONTROLLER_LINK_FOUND' if row['controller_ref'] in names else 'UNVERIFIED'
    return {'definitions':definitions,'controllers':controllers}
