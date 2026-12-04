import json
from pathlib import Path
from urllib.parse import urlparse

from wagtail.admin.panels import (
    FieldPanel, FieldRowPanel, InlinePanel, MultiFieldPanel
)
from wagtail.blocks import (
    BooleanBlock, CharBlock, TextBlock, RichTextBlock, URLBlock, ChoiceBlock,
    StreamBlock, StructBlock, StructValue,
)
from wagtail.contrib.table_block.blocks import TableBlock
from wagtail.documents.blocks import DocumentChooserBlock
from wagtail.embeds.blocks import EmbedBlock
from wagtail.images.blocks import ImageBlock as WagtailImageBlock
from wagtail.rich_text import RichText
from wagtailmedia.blocks import VideoChooserBlock

from encyclopedia import ddr

# list of media block types needed when parsing Article.body
MEDIA_BLOCK_TYPES = [
    'imageblock',
    'videoblock',
    'documentblock',
    'ddrobjectblock',
]

# media blocks that can appear in a carousel
CAROUSEL_BLOCK_TYPES = MEDIA_BLOCK_TYPES

# media blocks that are not still images and have a display image
MEDIA_THUMBNAIL_BLOCK_TYPES = [
    'videoblock',
    'documentblock',
]


class ArticleTextBlock(RichTextBlock):
    class Meta:
        template = 'patterns/components/rich_text/rich_text.html'


class DataboxBlock(StructBlock):
    pass


"""
MariaDB [encycpsms]> describe sources_source;
    id               | int(11)
    created          | datetime
    modified         | datetime
    published        | tinyint(1)
    densho_id        | varchar(255)
    headword         | varchar(255) # discard
    encyclopedia_id  | varchar(255)
    caption          | longtext
    caption_extended | longtext
    courtesy         | longtext
    institution_id   | varchar(255) # "Vol. 21, Sec. C, WRA no. C-705", "hwrd0148", "LC-DIG-hec-23812", ...
    collection_name  | varchar(255) # "Jiro Onuma papers (#2000-27)", "FSA-OWI Collection", ...
    external_url     | varchar(200) # "http://ddr.densho.org/ddr/densho/242/29/", "http://www.oac.cdlib.org/ark:/13030/ft800007k2/?brand=oac4", ...
    creative_commons | tinyint(1)
    original         | varchar(100)
    original_size    | int(11)
    streaming_url    | varchar(200) # ex: rtmp://streaming.densho.org/denshostream/production/encyclopedia/en-denshovh-kyuri-01-0007-1.mp4
    transcript       | varchar(100) # sources/1/1577/en-denshovh-bdennis-02-0005-1.htm
    display          | varchar(100)
    update_display   | tinyint(1)
    media_format     | varchar(32)
    aspect_ratio     | varchar(32)
    notes            | longtext     # not used

Observations:
- densho_id: DDR ID, blank, "densho", "denshopd-NNN-NNNNN", "denshovh-NAME-NN-NNNN", "sos_NN-NAME-N"
- external_url is DDR URL WHEN densho_id is DDR ID
- external_url is blank   WHEN densho_id = "sos_NN-NAME-N"
- external_url is blank   WHEN densho_id is well-formed denshopd-*/denshovh-* EXCEPT "denshopd-p10-00012" -> "http://ddr.densho.org/ddr/densho/10/12/"
- 14 rows where caption_extended AND collection_name AND institution_id populated
- 31 unpublished items (1 document, 30 images)

TODO if DDRID, make external_url to DDR
TODO ? put densho_id "denshopd-*" or "denshovh-*" in external_url?
TODO ? put densho_id "sos_NN-NAME-N" in external_url?
TODO ? keep collection_name,institution_id? append to caption_extended?
TODO do migration on same machine as encyc-psms

templates/wikiprox/source.html
    source.encyclopedia_id  # discard, it's just the filename
    source.densho_id        # put DDR IDs in ext_url
    source.institution_id   # IMPORTANT: 175 records ! ! !
    source.collection_name  # IMPORTANT: 159 records ! ! !
    source.caption
    source.caption_extended
    source.courtesy
    source.creative_commons
    if source.media_format == 'document':  -> https://docs.wagtail.org/en/v2.16.2/editor_manual/documents_images_snippets/documents.html
        source.institution_id
        source.collection_name
        #source.external_url
        #source.original_path
        #source.original_size
        #document_download_url
    if source.media_format == 'image':
        source.institution_id
        source.collection_name
        source.external_url
        #source.img_url_local  # get from wagtail..Image?
        #source.img_path       # get from wagtail..Image?
        #source.original_size  # get from wagtail..Image?
    if source.media_format == 'video' -> https://github.com/torchbox/wagtailmedia
        source.img_url_local   # get from wagtailmedia?
        source.aspect_ratio    # get from wagtailmedia?
        source.streaming_path  # discard: not used
        source.rtmp_path       # TODO 253 rows of rtmp://streaming.densho.org/denshostream/ links, but these are all .mp4 files
        source.transcript_path
"""


class ImageBlockStructValue(StructValue):
    def modal(self):
        caption = ' '.join([
            self.get('caption'), self.get('caption2'),
            self.get('courtesy')
        ])
        ddr_id = ''
        if 'ddr-' in self.get('ext_url', ''):
            ddr_id = urlparse(self.get('ext_url')).path.replace('/','')
        source_type = 'image'
        source = self.get(source_type)
        if source:
            filename = Path(source.file.name).name
            encyclopedia_id = filename
            download_url = source.file.url
            try:
                download_size = source.file.size
            except FileNotFoundError:
                download_size = None
            cite_url = f"/cite/{source.title}/"
            view_url = f"/sources/{source_type}/{source.title}/"
        else:
            encyclopedia_id = None
            download_url = None
            download_size = None
            cite_url = None
            view_url = None
        return {
            'modal_id': self.get('modal_id'),
            'open': False,
            'media_type': 'Image',
            'image': source,
            'title': self.get('caption'),
            'content': caption,
            'caption': caption,
            'densho_id': ddr_id,
            'download_url': download_url,
            'download_size': download_size,
            'cite_url': cite_url,
            'view_url': view_url,
            'creative_commons': self.get('creative_commons'),
        }

class ImageBlock(StructBlock):
    signature = BooleanBlock(required=False)
    image = WagtailImageBlock(required=True)
    caption = TextBlock(required=False)
    caption2 = TextBlock(required=False)
    courtesy = CharBlock(required=False)
    creative_commons = BooleanBlock(required=False)
    ext_url = URLBlock(required=False)

    class Meta:
        icon = 'image'
        label = 'Image'
        template = 'patterns/components/full_width_image/full_width_image.html'
        value_class = ImageBlockStructValue

    @staticmethod
    def block_from_source(source, source_pks_by_encycid):
        """StreamField representation of ImageBlock from PSMS source"""
        block = {
            'type': 'imageblock',
            'value': {
                'encyclopedia_id': source['encyclopedia_id'],
                'caption': source['caption'],
                'caption2': source['caption_extended'],
                'courtesy': source['courtesy'],
                'creative_commons': source['creative_commons'],
                'ext_url': source['external_url'],
            }
        }
        image_pk = source_pks_by_encycid['image'].get(source['encyclopedia_id'])
        if image_pk:
            block['image'] = {
                'image': image_pk,
                'contextual_alt_text': source['caption'],
                'decorative': False,
            }
        return block

    def get_context(self, value, parent_context=None):
        context = super().get_context(value, parent_context=parent_context)
        # add our block value as the "item" variable for the template
        context['item'] = value
        return context


class VideoBlockStructValue(StructValue):
    def modal(self):
        caption = ' '.join([
            self.get('caption'), self.get('caption2'),
            self.get('courtesy'),
        ])
        ddr_id = ''
        if 'ddr-' in self.get('ext_url', ''):
            ddr_id = urlparse(self.get('ext_url')).path.replace('/','')
        source_type = 'video'
        source = self.get(source_type)
        if source:
            filename = Path(source.file.name).name
            encyclopedia_id = filename
            download_url = source.file.url
            try:
                download_size = source.file.size
            except FileNotFoundError:
                download_size = None
            cite_url = f"/cite/{source.title}/"
        else:
            filename = None
            encyclopedia_id = None
            download_url = None
            download_size = None
            cite_url = None
        display_type = 'display'
        display = self.get(display_type)
        if display:
            view_url = display.file.url
        else:
            view_url = None
        return {
            'modal_id': self.get('modal_id'),
            'open': False,
            'media_type': 'Video',
            'video': source,
            'title': self.get('caption'),
            'content': caption,
            'caption': caption,
            'densho_id': ddr_id,
            'download_url': download_url,
            'download_size': download_size,
            'cite_url': cite_url,
            'view_url': view_url,
            'creative_commons': self.get('creative_commons'),
        }

class VideoBlock(StructBlock):
    """
    if source.media_format == 'video' -> https://github.com/torchbox/wagtailmedia
        source.img_url_local
        source.aspect_ratio
        source.streaming_path
        source.rtmp_path
        source.transcript_path
    """
    signature = BooleanBlock(required=False)
    video = VideoChooserBlock(required=False)
    display = WagtailImageBlock(required=False)
    transcript = DocumentChooserBlock(required=False)
    caption = TextBlock(required=False)
    caption2 = TextBlock(required=False)
    courtesy = CharBlock(required=False)
    creative_commons = BooleanBlock(required=False)

    class Meta:
        icon = 'media'
        label = 'Video'
        template = 'patterns/components/full_width_image/full_width_image.html'
        value_class = VideoBlockStructValue

    @staticmethod
    def block_from_source(source, source_pks_by_encycid):
        """StreamField representation of VideoBlock from PSMS source"""
        block = {
            'type': 'videoblock',
            'value': {
                'encyclopedia_id': source['encyclopedia_id'],
                'caption': source['caption'],
                'caption2': source['caption_extended'],
                'courtesy': source['courtesy'],
                'creative_commons': source['creative_commons'],
            }
        }
        video_pk = source_pks_by_encycid['video'].get(
            source['encyclopedia_id']
        )
        if video_pk:
            block['video'] = video_pk
        display_pk = source_pks_by_encycid['image'].get(
            source['encyclopedia_id']
        )
        if display_pk:
            block['display'] = {
                'image': display_pk,
                'contextual_alt_text': source['caption'],
                'decorative': False,
            }
        transcript_pk = source_pks_by_encycid['document'].get(
            source['encyclopedia_id']
        )
        if transcript_pk:
            block['transcript'] = transcript_pk
        return block

    def get_context(self, value, parent_context=None):
        context = super().get_context(value, parent_context=parent_context)
        # add our block value as the "item" variable for the template
        context['item'] = value
        return context


class DocumentBlockStructValue(StructValue):
    def modal(self):
        caption = ' '.join([
            self.get('caption'), self.get('caption2'),
            self.get('courtesy'),
        ])
        ddr_id = ''
        if 'ddr-' in self.get('ext_url', ''):
            ddr_id = urlparse(self.get('ext_url')).path.replace('/','')
        source_type = 'document'
        source = self.get(source_type)
        if source:
            filename = Path(source.file.name).name
            encyclopedia_id = filename
            download_url = source.file.url
            try:
                download_size = source.file.size
            except FileNotFoundError:
                download_size = None
            cite_url = f"/cite/{source.title}/"
            view_url = f"/sources/{source_type}/{source.title}/"
        else:
            encyclopedia_id = None
            download_url = None
            download_size = None
            cite_url = None
            view_url = None
        return {
            'modal_id': self.get('modal_id'),
            'open': False,
            'media_type': 'Document',
            'document': source,
            'title': self.get('caption'),
            'content': caption,
            'caption': caption,
            'densho_id': ddr_id,
            'download_url': download_url,
            'download_size': download_size,
            'cite_url': cite_url,
            'view_url': view_url,
            'creative_commons': self.get('creative_commons'),
        }

class DocumentBlock(StructBlock):
    """
    if source.media_format == 'document':  -> https://docs.wagtail.org/en/v2.16.2/editor_manual/documents_images_snippets/documents.html
        source.original_path
        source.original_size
        document_download_url
    """
    signature = BooleanBlock(required=False)
    document = DocumentChooserBlock(required=True)
    display = WagtailImageBlock(required=False)
    caption = TextBlock(required=False)
    caption2 = TextBlock(required=False)
    courtesy = CharBlock(required=False)
    creative_commons = BooleanBlock(required=False)
    ext_url = URLBlock(required=False)

    class Meta:
        icon = 'doc-full'
        label = 'Document'
        template = 'patterns/components/full_width_image/full_width_image.html'
        value_class = DocumentBlockStructValue

    @staticmethod
    def block_from_source(source, source_pks_by_encycid):
        """StreamField representation of DocumentBlock from PSMS source"""
        block = {
            'type': 'documentblock',
            'value': {
                'encyclopedia_id': source['encyclopedia_id'],
                'caption': source['caption'],
                'caption2': source['caption_extended'],
                'courtesy': source['courtesy'],
                'creative_commons': source['creative_commons'],
                'ext_url': source['external_url'],
            }
        }
        document_pk = source_pks_by_encycid['document'].get(
            source['encyclopedia_id']
        )
        if document_pk:
            block['document'] = document_pk
        display_pk = source_pks_by_encycid['image'].get(
            source['encyclopedia_id']
        )
        if display_pk:
            block['display'] = {
                'image': display_pk,
                'contextual_alt_text': source['caption'],
                'decorative': False,
            }
        return block

    def get_context(self, value, parent_context=None):
        context = super().get_context(value, parent_context=parent_context)
        # add our block value as the "item" variable for the template
        context['item'] = value
        return context


class DDRObjectBlockStructValue(StructValue):
    def meta(self):
        """Sometimes you get back a dict, sometimes it's a str. It's Wagtail"""
        metadata = self.get('metadata')
        if not isinstance(metadata, dict):
            text = self.get('metadata').replace("'", '"')
            try:
                metadata = json.loads(text)
            except json.JSONDecodeError:
                metadata = {}
        return metadata

    def modal(self):
        metadata = self.meta()
        return {
            'modal_id': self.get('modal_id'),
            'open': False,
            'media_type': 'Image',
            'title': self.get('caption'),
            'caption': self.get('caption'),
            'courtesy': self.get('courtesy'),
            'object_url': self.get('object_url'),
            'image_url': metadata.get('image_url'),
            'download_url': metadata.get('download_url'),
            'download_size': metadata.get('download_size'),
            'ddr_rights': metadata.get('rights'),
            'densho_id': metadata.get('ddr_id'),
            'model': metadata.get('model',''),
        }

class DDRObjectBlock(StructBlock):
    signature = BooleanBlock(required=False)
    object_url = CharBlock(required=True, help_text='DDR Object URL')
    metadata = TextBlock(required=False)
    caption = RichTextBlock(required=False)
    courtesy = RichTextBlock(required=False)

    class Meta:
        icon = 'image'
        label = 'DDR Object'
        template = 'patterns/components/ddrobject/ddrobject.html'
        value_class = DDRObjectBlockStructValue

    def get_context(self, value, parent_context=None):
        context = super().get_context(value, parent_context=parent_context)
        # add our block value as the "item" variable for the template
        context['item'] = value
        #context['item']['modal_id'] = self.id
        return context

    def update_ddrobject_embeds(article, request=None):
        for block in article.body:
            if block.block_type == 'ddrobjectblock':
                data = ddr.get_ddrobject_embed_info(block)
                # metadata
                block.value['metadata'] = json.dumps({
                    'ddr_id': data.get('id').strip(),
                    'model': data.get('model').strip(),
                    'image_url': data['links']['img'].strip(),
                    'download_url': data['links']['download'].strip(),
                    'download_size': data['size'],
                    'rights': data.get('rights').strip(),
                })
                # don't populate caption,courtesy unless empty
                if not block.value['caption']:
                    text = '\n'.join([
                        data['title'].strip(),
                        data['description'].strip(),
                    ])
                    block.value['caption'] = RichText(text)
                if not block.value['courtesy']:
                    text = data['credit'].strip()
                    block.value['courtesy'] = RichText(text)


HEADING_LEVEL_NAMES = {
    'h2': 'two',
    'h3': 'three',
    'h4': 'four',
}
class HeadingStructValue(StructValue):
    def heading_level(self):
        size = self.get('size', 'h2')
        if size and (size in HEADING_LEVEL_NAMES.keys()):
            return HEADING_LEVEL_NAMES[size]
        return 'two'

class HeadingBlock(StructBlock):
    heading_text = CharBlock(classname='title', required=True)
    size = ChoiceBlock(
        choices=[
            ('', 'Select a heading size'),
            ('h2', 'H2'),
            ('h3', 'H3'),
            ('h4', 'H4'),
        ],
        blank=True,
        required=False,
    )

    admin_panels = [
        FieldRowPanel([
            FieldPanel('heading_text'),
            FieldPanel('size'),
        ], heading='Header'),
    ]

    class Meta:
        icon = 'title'
        template = 'patterns/components/heading/heading.html'
        value_class = HeadingStructValue


class EncycStreamBlock(StreamBlock):
    heading_block = HeadingBlock()
    paragraph_block = RichTextBlock(icon='pilcrow')
    image_block = ImageBlock()
    embed_block = EmbedBlock(
        help_text='Insert a URL to embed. For example, https://youtu.be/sWqDIZxO-nU',
        icon='media',
    )


class QuoteBlock(StructBlock):
    quotation = RichTextBlock(icon='pilcrow')
    attribution = CharBlock(required=False)

    admin_panels = [
        MultiFieldPanel([
            FieldPanel('quotation'),
            FieldPanel('attribution'),
        ], heading='Quotation'),
    ]

    class Meta:
        icon = 'openquote'
        template = 'patterns/components/quote_block/quote_block.html'


DEFAULT_TABLE_OPTIONS = {
    "minSpareRows": 1,
    "startRows": 5,
    "startCols": 5,
    "colHeaders": False,
    "rowHeaders": False,
    "contextMenu": [
        "row_above",
        "row_below",
        "remove_row",
        "---------",
        "col_left",
        "col_right",
        "remove_col",
        "---------",
        "undo",
        "redo",
    ],
    "editor": "text",
    "stretchH": "all",
    #"height": 108,
    #"language": language,
    "renderer": "text",
    "autoColumnSize": False,
}

class TableBlock(StreamBlock):
    table = TableBlock(table_options=DEFAULT_TABLE_OPTIONS)


class DataboxCampBlock(StructBlock):
    sos_uid                = CharBlock(required=False, label='Sites of Shame UID')  # SoSUID
    densho_name            = CharBlock(required=False, label='Densho name')  # DenshoName
    usg_name               = CharBlock(required=False, label='US Gov name')  # USGName
    facility_type_url      = URLBlock(required=False, label='Facility type URL')  # Type
    facility_type          = CharBlock(required=False, label='Facility type')  # Type
    admin_agency           = CharBlock(required=False, label='Administrative agency')  # AdminAgency
    date_opened            = CharBlock(required=False, label='Date opened')  # DateOpened
    date_closed            = CharBlock(required=False, label='Date closed')  # DateClosed
    location_name          = CharBlock(required=False, label='Location')  # LocationName
    city_name              = CharBlock(required=False, label='City')  # CityName
    state_name             = CharBlock(required=False, label='State name')  # StateName
    gis_lat                = CharBlock(required=False, label='Latitude')  # GISLat
    gis_long               = CharBlock(required=False, label='Longitude')  # GISLong
    gis_tgn_id             = CharBlock(required=False, label='GIS TGN ID')  # GISTGNId
    description            = TextBlock(required=False, label='General description')  # Description
    current_disposition    = TextBlock(required=False, label='Current disposition')  # CurrentDisposition
    population_description = TextBlock(required=False, label='Population description')  # PopulationDescription
    exit_destination       = CharBlock(required=False, label='Exit destination')  # ExitDestination
    peak_population        = CharBlock(required=False, label='Peak population')  # PeakPopulation
    peak_date              = CharBlock(required=False, label='Peak date')  # PeakDate
    nps_link               = URLBlock(required=False, label='National Park Service Info')  # NPSMoreInfoResourceLink
    official_link          = URLBlock(required=False, label='Other Info')  # OfficialResourceLink

    admin_panels = [
        MultiFieldPanel([
            FieldPanel('sos_uid'),
            FieldPanel('densho_name'),
            FieldPanel('usg_name'),
            FieldPanel('facility_type_url'),
            FieldPanel('facility_type'),
            FieldPanel('admin_agency'),
            FieldPanel('date_opened'),
            FieldPanel('date_closed'),
            FieldPanel('location_name'),
            FieldPanel('city_name'),
            FieldPanel('state_name'),
            FieldPanel('gis_lat'),
            FieldPanel('gis_long'),
            FieldPanel('gis_tgn_id'),
            FieldPanel('description'),
            FieldPanel('current_disposition'),
            FieldPanel('population_description'),
            FieldPanel('exit_destination'),
            FieldPanel('peak_population'),
            FieldPanel('peak_date'),
            FieldPanel('nps_link'),
            FieldPanel('official_link'),
        ], heading='Databox Camp'),
    ]

    class Meta:
        label = 'Databox Camp'
        template = 'encyclopedia/blocks/databox_camp_block.html'
