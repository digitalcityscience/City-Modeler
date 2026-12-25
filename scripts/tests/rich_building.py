"""A building that says more than the scene holds, for the tests of what a new version keeps (round 6 of the job design):
several names, functions and addresses, an identifier, every type of generic attribute, a set, a relation, a colour theme."""
import re


def write(source, path, heights=""):
    """Enrich the first of the buildings of ``source`` (CityGML 3.0); its id and that of its neighbour."""
    t = open(source, encoding="utf-8").read()
    members = re.findall(r"<cityObjectMember>.*?</cityObjectMember>", t, re.S)
    a = members[0]
    gid = re.search(r'Building gml:id="([^"]+)"', a)[1]
    other = re.search(r'Building gml:id="([^"]+)"', members[1])[1]
    head = ('<gml:description>Listed building, keep facade</gml:description>'
            '<gml:identifier codeSpace="http://example.org/register">REG-4711</gml:identifier>'
            '<gml:name codeSpace="http://example.org/official">Town Hall</gml:name><gml:name>Old name: Rathaus</gml:name>')
    a = re.sub(r'(<bldg:Building gml:id="[^"]+">)', r'\1' + head, a)
    a = a.replace('<creationDate>2023-02-23T00:00:00Z</creationDate>',
                  '<creationDate>2023-02-23T00:00:00Z</creationDate><validFrom>1999-05-01T00:00:00Z</validFrom><validTo>2040-01-01T00:00:00Z</validTo>')
    g = lambda kind, name, value, extra="": f'<genericAttribute><gen:{kind}><gen:name>{name}</gen:name><gen:value{extra}>{value}</gen:value></gen:{kind}></genericAttribute>'
    attrs = (g("MeasureAttribute", "RoofArea", "123.5", ' uom="m2"') +
             '<genericAttribute><gen:CodeAttribute><gen:name>Protection</gen:name><gen:value codeSpace="http://example.org/codes">A2</gen:value></gen:CodeAttribute></genericAttribute>' +
             g("UriAttribute", "Permit", "http://example.org/permit/17") + g("DateAttribute", "Inspected", "2024-03-05") +
             g("IntAttribute", "Flats", "12") + g("DoubleAttribute", "Ratio", "0.25") +
             '<genericAttribute><gen:GenericAttributeSet><gen:name>Survey</gen:name>' +
             (g("StringAttribute", "Stand", "2022-11-30") + g("IntAttribute", "Points", "400")).replace("genericAttribute>", "gen:genericAttribute>") +
             '</gen:GenericAttributeSet></genericAttribute>')
    a = a.replace('<genericAttribute>', attrs + '<genericAttribute>', 1)
    # relation to the neighbour
    a = a.replace('<boundary>', f'<relatedTo><CityObjectRelation><relationType>adjacentTo</relationType><relatedTo xlink:href="#{other}"/></CityObjectRelation></relatedTo><boundary>', 1)
    # an attribute and a name on one wall only
    a = a.replace('<lod2MultiSurface>', '<genericAttribute><gen:StringAttribute><gen:name>WallMaterial</gen:name><gen:value>brick</gen:value></gen:StringAttribute></genericAttribute><lod2MultiSurface>', 1)
    a = re.sub(r'(<con:WallSurface gml:id="[^"]+">)', r'\1<gml:name>North facade</gml:name>', a, count=1)
    a = a.replace('<bldg:function>31001_1120</bldg:function>',
                  '<bldg:class codeSpace="http://example.org/cls">habitation</bldg:class><bldg:function>31001_1120</bldg:function><bldg:function>31001_2000</bldg:function><bldg:usage>31001_1010</bldg:usage>')
    a = a.replace('<bldg:storeysAboveGround>5</bldg:storeysAboveGround>',
                  '<bldg:storeysAboveGround>5</bldg:storeysAboveGround><bldg:storeysBelowGround>1</bldg:storeysBelowGround>' + heights)
    a = a.replace('<xAL:PostCode>\n                <xAL:Identifier/>\n              </xAL:PostCode>',
                  '<xAL:AdministrativeArea><xAL:NameElement>Hamburg-Mitte</xAL:NameElement></xAL:AdministrativeArea><xAL:PostCode><xAL:Identifier>20355</xAL:Identifier></xAL:PostCode>')
    second = ('<bldg:address><Address><xalAddress><xAL:Address><xAL:Country><xAL:NameElement>Germany</xAL:NameElement></xAL:Country>'
              '<xAL:Locality xAL:Type="Town"><xAL:NameElement>Hamburg</xAL:NameElement></xAL:Locality><xAL:Thoroughfare xAL:Type="Street">'
              '<xAL:NameElement>Hinterhof</xAL:NameElement><xAL:Number>2a</xAL:Number></xAL:Thoroughfare></xAL:Address></xalAddress>'
              '<multiPoint><gml:MultiPoint srsName="urn:ogc:def:crs:EPSG::25832" srsDimension="3"><gml:pointMember><gml:Point><gml:pos>564850 5934330 19.3</gml:pos></gml:Point></gml:pointMember></gml:MultiPoint></multiPoint>'
              '</Address></bldg:address>')
    a = a.replace('</bldg:Building>', second + '</bldg:Building>')
    # an X3D colour on two surfaces (no texture)
    polys = re.findall(r'<gml:Polygon gml:id="([^"]+)"', a)[:2]
    app = ('<appearanceMember><app:Appearance><app:theme>heat</app:theme><app:surfaceData><app:X3DMaterial><app:diffuseColor>0.9 0.1 0.1</app:diffuseColor>'
           '<app:transparency>0.3</app:transparency>' + "".join(f'<app:target>#{p}</app:target>' for p in polys) +
           '</app:X3DMaterial></app:surfaceData></app:Appearance></appearanceMember>')
    out = t[:t.index("<cityObjectMember>")] + a + "".join(members[1:]) + app + "</CityModel>"
    open(path, "w", encoding="utf-8").write(out)
    return gid, other
